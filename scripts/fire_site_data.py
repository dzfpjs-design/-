"""Causal, fixed-camera features for offline plume ranking. No incident service access."""

import argparse
from collections import Counter, defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json

import cv2
import numpy as np

from scripts.fire_bench import checksum
from scripts.fire_feature_maps import checked, seal, store
from scripts.fire_fine_data import align
from scripts.fire_prior_cues import require
from scripts.fire_ridge_proposals import datasets

W, H, C = 960, 640, 8
SHAPE = (H, W, C)


def geometry(payload, size):
    frame = cv2.imdecode(np.frombuffer(payload, np.uint8), cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION)
    require(frame is not None and list(frame.shape[1::-1]) == size)
    frame = cv2.resize(frame, (W, H), interpolation=cv2.INTER_AREA)
    y = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    return y, cv2.pyrDown(y), cv2.addWeighted(frame[:, :, 0], 1.0, frame[:, :, 2], -1.0, 128.0)


def delta(a, b, gain):
    return cv2.addWeighted(a, gain, b, -gain, 128.0, dtype=cv2.CV_8U)


def detail(y):
    return cv2.blur(cv2.absdiff(y, cv2.blur(y, (5, 5))), (3, 3))


def align_map(now, past):
    shift = align(now, past)
    if shift is None:
        return None
    return np.array([[1.0, 0.0, shift[0]], [0.0, 1.0, shift[1]]], dtype=np.float32)


def anchored(now, past):
    """Conservative fallback for stationary low-texture views on the half-size grid.

    Require independent, unambiguous matches spread across the field. No attempt
    to follow a moving camera or to use an earlier scene to fill an occlusion.
    """
    if now.shape != past.shape or now.shape != (H // 2, W // 2):
        return None
    centres = []
    textured = 0
    for cy in range(40, H // 2, 80):
        for cx in range(48, W // 2, 96):
            tile = past[cy - 28 : cy + 28, cx - 32 : cx + 32]
            region = now[cy - 37 : cy + 37, cx - 41 : cx + 41]
            if cv2.meanStdDev(tile)[1].item() < 3.0:
                continue
            textured += 1
            corr = cv2.matchTemplate(region, tile, cv2.TM_CCOEFF_NORMED)
            _, peak, _, (x, y) = cv2.minMaxLoc(corr)
            if peak < 0.88 or max(abs(x - 9), abs(y - 9)) > 2:
                continue
            corr[y - 2 : y + 3, x - 2 : x + 3] = -1.0
            if peak - cv2.minMaxLoc(corr)[1] >= 0.035:
                centres.append((cx, cy, x - 9, y - 9))
    if len(centres) < max(5, 0.5 * textured):
        return None
    points = np.array(centres)
    offset = np.median(points[:, 2:], axis=0)
    chosen = points[np.linalg.norm(points[:, 2:] - offset, axis=1) <= 1.1]
    if (
        len(chosen) < max(5, 0.8 * len(centres))
        or np.ptp(chosen[:, 0]) < W // 4
        or np.ptp(chosen[:, 1]) < H // 8
    ):
        return None
    dx, dy = np.median(chosen[:, 2:], axis=0)
    return np.array([[1.0, 0.0, dx * 2], [0.0, 1.0, dy * 2]], dtype=np.float32)


def stationary(now, past):
    """Allow an identity transform only when two lower bands independently agree.

    Moving high clouds may dominate corner tracks. Require local texture, broad
    agreement and a near-zero phase shift in both lower bands, plus a coarse
    whole-view correlation check to reject large occlusions.
    """
    if now.shape != past.shape or now.shape != (H // 2, W // 2):
        return None
    if cv2.matchTemplate(now, past, cv2.TM_CCOEFF_NORMED)[0, 0] < 0.85:
        return None
    height = H // 8
    window = cv2.createHanningWindow((W // 2, height), cv2.CV_32F)
    for start in (2 * height, 3 * height):
        a, b = (x[start : start + height] for x in (now, past))
        if min(cv2.meanStdDev(x)[1].item() for x in (a, b)) < 4.0:
            return None
        if cv2.matchTemplate(a, b, cv2.TM_CCOEFF_NORMED)[0, 0] < 0.95:
            return None
        shift, response = cv2.phaseCorrelate(a.astype(np.float32), b.astype(np.float32), window)
        if not (response >= 0.60 and max(map(abs, shift)) <= 0.35):
            return None
    return np.eye(2, 3, dtype=np.float32)


def normalize(y, a):
    diff = cv2.subtract(y, a, dtype=cv2.CV_16S)
    return delta(diff, cv2.blur(diff, (81, 81)), 6.0)


def features(current, prior):
    y, reduced, color = current
    signals = [y, color, delta(y, cv2.blur(y, (11, 11)), 4.0), detail(y)]
    residuals, modes = [], []
    for image, small in prior:
        transform = align_map(reduced, small)
        mode = "corners"
        if transform is None:
            transform = stationary(reduced, small)
            mode = "stationary"
        if transform is None:
            transform = anchored(reduced, small)
            mode = "tiles"
        if transform is None:
            return None, []
        modes.append(mode)
        old = cv2.warpAffine(image, transform, (W, H), borderMode=cv2.BORDER_REFLECT_101)
        residuals.append(normalize(y, old))
    require(len(residuals) == 3)
    return np.dstack([*signals, *residuals, delta(signals[-1], detail(old), 12.0)]), modes


def history(items, stamp):
    # Use three actual observations. A long outage clears all reference slots.
    active = [p for p in items if 0 < stamp - p[0] <= 420]
    if len(active) < 3:
        return []
    return [active[-1], active[-(len(active) // 2 + 1)], active[0]]


def stream(rows, get):
    past = deque(maxlen=8)
    previous = None
    used = set()
    for row in rows:
        now = row["stamp"]
        require(row["watch"] not in used)
        used.add(row["watch"])
        if previous is not None:
            require(now > previous["stamp"] and row["group"] == previous["group"])
            if row["size"] != previous["size"] or now - previous["stamp"] > 150:
                past.clear()
        current = geometry(get(row), row["size"])
        refs = history(past, now)
        x, modes = features(current, [v[1:] for v in refs]) if refs else (None, [])
        past.append((now, *current[:2]))
        previous = row
        yield [v[0] for v in refs], x, modes


def identity(row):
    return {key: row[key] for key in ("group", "stamp", "size", "watch")}


def batches(rows):
    by_camera = defaultdict(list)
    for k, row in enumerate(rows):
        by_camera[row["group"]].append(k)
    return [sorted(indices, key=lambda j: rows[j]["stamp"]) for indices in by_camera.values()]


def version():
    return {
        file: checksum(Path(__file__).with_name(file).read_bytes())
        for file in ("fire_site_data.py", "fire_fine_data.py")
    }


def generate(dest, rows, get, workers=6):
    policy = version()

    def camera(group):
        source = [rows[i] for i in group]
        index = []
        for i, (refs, array, modes) in zip(group, stream(source, get), strict=True):
            pin = None
            if array is not None:
                require(array.shape == SHAPE and array.dtype == np.uint8)
                pin = store(dest / f"{i}.bin", array.tobytes())
            index.append((i, dict(input=identity(rows[i]), references=refs, methods=modes, array=pin)))
        return index

    items = [None] * len(rows)
    with ThreadPoolExecutor(workers) as pool:
        for group in pool.map(camera, batches(rows)):
            for i, item in group:
                items[i] = item
    require(all(items))
    print(
        dest.name,
        len(items),
        Counter("ok" if s["array"] else "motion" if s["references"] else "cold" for s in items),
        flush=True,
    )
    return seal(dest / "features.json", dict(policy=policy, items=items))


def load(dest, rows, digest):
    card = json.loads(checked(dest / "features.json", digest))
    require(card["policy"] == version())
    arrays = []
    for i, (row, record) in enumerate(zip(rows, card["items"], strict=True)):
        require(identity(row) == record["input"] and all(x < row["stamp"] for x in record["references"]))
        if record["array"] is None:
            arrays.append(None)
        else:
            buf = checked(dest / f"{i}.bin", record["array"])
            arrays.append(np.frombuffer(buf, np.uint8).reshape(SHAPE))
    return arrays


def build(root, encoded, output, evaluation):
    cv2.setNumThreads(1)
    sets = datasets(root, encoded)
    pins = {}
    for name in ("timeline", "days") if evaluation else ("train", "valid"):
        folder, rows = sets[name]

        def get(row, path=folder):
            return checked(path / (row["digest"] + ".watch.jpg"), row["watch"])

        pins[name] = generate(output / name, rows, get)
    print(seal(output / ("evaluation.json" if evaluation else "fitting.json"), pins), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for arg in ("root", "encoded", "output"):
        parser.add_argument(arg, type=Path)
    parser.add_argument("--evaluation", action="store_true")
    args = parser.parse_args()
    build(args.root.resolve(), args.encoded, args.output, args.evaluation)

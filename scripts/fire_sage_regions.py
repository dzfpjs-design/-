"""Original-pixel follow-up for frozen, already opened SmokeyNet decisions only."""

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass
from hashlib import sha256
import json
from math import ceil
from multiprocessing import get_context
from pathlib import Path
from time import perf_counter

from scripts import fire_blind_infer as archive
from scripts import fire_sage as sage
from scripts.fire_blind_infer import check, digest, freeze

DEVELOPMENT = "548c5459a79b5db030b518571b85dd7c21ee8e978e76fedeb2be6ef05c31d6ee"
FRANCE = "9414f9f7622dc7c24f11e4952eea31035771584e9411ed03ed7c08bff735366f"
SCALES = {"full": None, "near": 1.5, "wide": 3.0}
TARGETS = ("raccoon", "quokka")


def read(file, expected):
    raw = file.read_bytes()
    check(sha256(raw).hexdigest() == expected, "Source digest mismatch")
    return json.loads(raw)


@dataclass(frozen=True)
class Input:
    folder: Path
    relative: str
    key: str
    tile: list


def load_archive(root, earlier):
    """Resolve byte identities and crop coordinates. No review data, labels or clocks sent to workers."""
    index = read(earlier / "index.json", DEVELOPMENT)
    plan = read(earlier / "plan.json", index["run"])
    seqs = sorted(archive.development(root), key=lambda s: s.key)
    check(
        plan["binding"] == {"mode": "development"}
        and plan["inputs"] == [s.identity() for s in seqs]
    )
    check(
        plan["recipe"]["weights"][0] == sage.PIN
        and plan["recipe"]["thresholds"][0] == sage.THRESHOLD
    )
    packets = {}
    tasks = []
    for s in seqs:
        rows = archive.cached(earlier, s, index["run"])
        check(rows and digest(rows) == index["views"][s.key])
        packets[s.key] = rows
        for name, p in zip(s.files, rows, strict=True):
            sm = p["smokeynet"]
            if sm and sm["response"]:
                tasks.append(Input(s.folder, name, p["sha256"], sm["box"]))
    check(set(packets) == set(index["views"]) and len(tasks) == 452)
    return packets, tasks


def france(root):
    from scripts.fire_sage_score import verify

    base = root / "追加日期"
    src = read(root / "SmokeyNet/france50.forecast.json", FRANCE)
    check(src["plan"]["model"] == sage.PIN)
    _, pairs = sage.evaluate_inputs(base / "inputs.json", "france50")
    tasks = []
    for p, (now, prior) in zip(src["outputs"], pairs, strict=True):
        verify(p, now, prior)
        if p["response"]:
            tasks.append(Input(base.resolve(), now["file"], now["digest"], p["best"]))
    check(len(tasks) == 22)
    return src["outputs"], tasks


def crop(tile, w, h, scale):
    """Shift at source edges rather than padding or clipping a plume to the tile."""
    if scale is None:
        return (0, 0, w, h)
    x, y, u, v = tile
    check(0 <= x < u <= 1 and 0 <= y < v <= 1 and scale >= 1)
    size = min(w, h, ceil(scale * max((u - x) * w, (v - y) * h)))
    left = max(0, min(w - size, round((x + u) * w / 2 - size / 2)))
    t = max(0, min(h - size, round((y + v) * h / 2 - size / 2)))
    check(
        left <= x * w and t <= y * h and left + size >= u * w and t + size >= v * h,
        "Tile outside selected crop",
    )
    return (left, t, left + size, t + size)


def select(boxes, rect, w, h, tile):
    """Keep one spatially supported proposal. Reject cuts inside the camera frame."""
    left, t, r, b = rect
    x, y, u, v = tile
    previous = 1.0
    for score, (a, c, d, e) in boxes:
        check(0 <= a < d <= 1 and 0 <= c < e <= 1 and 0.001 <= score <= previous)
        previous = score
        if (
            (left and a <= 0.01)
            or (t and c <= 0.01)
            or (r < w and d >= 0.99)
            or (b < h and e >= 0.99)
        ):
            continue
        region = [
            (left + a * (r - left)) / w,
            (t + c * (b - t)) / h,
            (left + d * (r - left)) / w,
            (t + e * (b - t)) / h,
        ]
        if (
            x <= (region[0] + region[2]) / 2 <= u
            and y <= (region[1] + region[3]) / 2 <= v
        ):
            return [score, region]
    return None


def start(folder):
    from scripts import fire_canopy as c

    global MODELS
    MODELS = {name: c.load(folder, name) for name in TARGETS}
    for model in MODELS.values():
        check(model.get_providers() == ["CPUExecutionProvider"])


def infer(item):
    from scripts import fire_canopy as c, fire_bench

    image = fire_bench._decode(
        fire_bench._read(item.folder, {"file": item.relative, "sha256": item.key})
    )
    h, w = image.shape[:2]
    scores = {}
    for mode, scale in SCALES.items():
        rect = crop(item.tile, w, h, scale)
        x, y, u, v = rect
        segment = image[y:v, x:u]
        scores[mode] = {
            k: select(c.detect(m, segment), rect, w, h, item.tile)
            for k, m in MODELS.items()
        }
    return dict(key=item.key, tile=item.tile, size=[w, h], scores=scores)


def seal(folder, job, group, rows):
    check([(r["key"], r["tile"]) for r in rows] == [(s.key, s.tile) for s in group])
    content = dict(job=job, rows=rows)
    freeze(
        folder / (group[0].key + ".json"), dict(content=content, sha256=digest(content))
    )


def replay(root, earlier, folder, workers):
    import cv2
    import numpy
    import onnxruntime
    from scripts import fire_canopy as c

    _, tasks = load_archive(root, earlier)
    _, other = france(root)
    combined = sorted(tasks + other, key=lambda t: t.key)
    check(len({t.key for t in combined}) == len(combined))
    tiles = [sage.box(i) for i in range(len(sage.TILES))]
    check(all(t.tile in tiles for t in combined) and 1 <= workers <= 16)
    folder.mkdir(exist_ok=True, mode=0o700)
    archive.private_folder(folder)
    sources = archive.recipe(False)["sources"]
    sources.update(
        {
            f.name: sha256(f.read_bytes()).hexdigest()
            for f in (Path(__file__), Path(c.__file__))
        }
    )
    job = freeze(
        folder / "plan.json",
        dict(
            source=[DEVELOPMENT, FRANCE],
            inputs=[[t.key, t.tile] for t in combined],
            scales=SCALES,
            threshold=0.5,
            policy="raccoon-near",
            models={k: c.MODELS[k][2] for k in TARGETS},
            versions=[numpy.__version__, cv2.__version__, onnxruntime.__version__],
            sources=sources,
            acceptance=False,
            field_evidence=False,
        ),
    )
    groups = [combined[i : i + 6] for i in range(0, len(combined), 6)]
    todo = []
    for group in groups:
        file = folder / (group[0].key + ".json")
        if not file.exists():
            todo.append(group)
            continue
        record = json.loads(file.read_bytes())
        seal(folder, job, group, record["content"]["rows"])
    if todo:
        check(not (folder / "index.json").exists(), "Incomplete frozen results")
        begin = perf_counter()
        with ProcessPoolExecutor(
            max_workers=workers,
            mp_context=get_context("spawn"),
            initializer=start,
            initargs=(root / c.HOME / "权重",),
        ) as pool:
            queue = {pool.submit(batch, g): g for g in todo}
            for n, future in enumerate(as_completed(queue), 1):
                seal(folder, job, queue[future], future.result())
                if not n % 5 or n == len(todo):
                    print(
                        f"Completed {len(groups) - len(todo) + n}/{len(groups)} in {perf_counter() - begin:.1f}s",
                        flush=True,
                    )
    index = {
        g[0].key: sha256((folder / (g[0].key + ".json")).read_bytes()).hexdigest()
        for g in groups
    }
    print(freeze(folder / "index.json", dict(job=job, groups=index)))


def batch(group):
    return [infer(x) for x in group]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("root", "earlier", "folder"):
        parser.add_argument(arg, type=Path)
    parser.add_argument("--workers", type=int, default=4)
    replay(**vars(parser.parse_args()))

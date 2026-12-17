"""Exploratory causal search for brightening at a stationary textured surface."""

from concurrent.futures import ThreadPoolExecutor
import argparse
from pathlib import Path

import cv2
import numpy as np

from scripts.fire_cloudmotion import W, H
from scripts.fire_cloudmotion_replay import PARTS, sources, decode, stored
from scripts.fire_external_fetch import save
from scripts.fire_onset import lock, require
from scripts.fire_plume_inputs import partition, file_sha


def past(history, current):
    selected = []
    for low, high, want in [(42, 93, 60), (240, 400, 300), (540, 900, 720)]:
        eligible = [
            x
            for x in history
            if x["group"] == current["group"]
            and x["size"] == current["size"]
            and x["digest"] != current["digest"]
            and low <= current["stamp"] - x["stamp"] <= high
        ]
        if not eligible:
            return []
        selected.append(
            min(eligible, key=lambda x: (abs(current["stamp"] - x["stamp"] - want), x["stamp"]))
        )
    return selected if len({x["digest"] for x in selected}) == 3 else []


def suspect(now, recent, mid, far):
    if any(x.shape != (H, W) or x.dtype != np.uint8 for x in (now, recent, mid, far)):
        raise ValueError("Expected full grayscale view")
    baseline = np.maximum(mid, far).astype(np.float32)
    noise = cv2.absdiff(mid, far).astype(np.float32)

    def signal(image):
        raw = image.astype(np.float32) - baseline
        return raw - cv2.blur(raw, (31, 31)) - 0.5 * noise

    a = signal(now)
    b = signal(recent)
    sustained = np.minimum(a, b)
    mask = (sustained > 18).astype(np.uint8)
    mask[:30] = 0
    mask[-40:] = 0
    mask[:, :30] = 0
    mask[:, -30:] = 0
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    options = []
    detail = cv2.absdiff(mid, cv2.GaussianBlur(mid, (3, 3), 0))
    for i in range(1, count):
        x, y, w, h, n = map(int, stats[i])
        if not 3 <= n <= 160 or w > 25 or h > 25:
            continue
        cx = x + w // 2
        cy = y + h
        area = np.s_[cy : cy + 14, cx - 13 : cx + 14]
        fixed = int(((detail[area] >= 2) & (noise[area] < 12)).sum())
        if fixed < 26:
            continue
        top = np.s_[cy - 18 : cy, cx - 14 : cx + 15]
        variable = int(((np.abs(a[top] - b[top]) > 10) & (np.maximum(a[top], b[top]) > 15)).sum())
        if variable < 6:
            continue
        inside = labels[y : y + h, x : x + w] == i
        peak = float(np.mean(sustained[y : y + h, x : x + w][inside]))
        score = peak * np.sqrt(min(n, 24)) * np.sqrt(min(variable, 40))
        options.append(
            dict(
                x=cx / W,
                y=(cy - 1) / H,
                score=round(float(score), 3),
                fixed=fixed,
                active=variable,
                pixels=n,
            )
        )
    return max(options, key=lambda v: v["score"], default=None)


def examine(base, seq, tracks):
    history = []
    cache = {}
    results = []
    for row in seq:
        history = [x for x in history if row["stamp"] - x["stamp"] <= 900]
        cache = {x["digest"]: cache[x["digest"]] for x in history}
        key = row["digest"]
        cache[key] = decode(base, row)
        state = tracks[key]
        refs = past(history, row)
        reason = None
        if len(refs) != 3:
            reason = "history"
        elif state["state"] != "measured" or state["ground"] < 8 or state["sectors"] < 3:
            reason = "landmarks"
        elif state["cells"] >= 24 and state["columns"] >= 5:
            reason = "wide_change"
        point = None if reason else suspect(cache[key], *[cache[x["digest"]] for x in refs])
        results.append(
            dict(
                group=row["group"],
                key=key,
                stamp=row["stamp"],
                point=point,
                skip=reason,
                refs=[x["digest"] for x in refs],
            )
        )
        history.append(row)
    return results


def search(root, dest, workers=2):
    require(1 <= workers <= 4, "Worker count")
    cv2.setNumThreads(1)
    work = dest / "anchors"
    work.mkdir(exist_ok=True)
    lock(work / "method.json", dict(engine=file_sha(Path(__file__)), motion=file_sha(dest / "index.json")))
    for part in PARTS[:5]:
        path = work / (part + ".json")
        if path.exists():
            continue
        # No detector scores, human boxes or event times enter the search.
        tracks = {entry["key"]: entry for entry, _ in stored(root, dest, part)}
        source, rows, _ = sources(root, part)
        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = {
                x["key"]: x
                for batch in pool.map(lambda seq: examine(source, seq, tracks), partition(rows))
                for x in batch
            }
        lock(path, [results[x["digest"]] for x in rows])
        save(work / "progress.json", dict(completed=part))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("dest", type=Path)
    args = parser.parse_args()
    search(args.root, args.dest)

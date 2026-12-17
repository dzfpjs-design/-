"""Locked, read-only archive evaluation of camera-to-camera verification advice."""

from concurrent.futures import ThreadPoolExecutor
from collections import Counter
from pathlib import Path
import argparse

import cv2
import numpy as np

from scripts import fire_cloudmotion as motion
from scripts.fire_onset import fingerprint, lock, read, require, serialize
from scripts.fire_external_fetch import save
from scripts.fire_plume_inputs import file_sha, partition


FOLDERS = {
    "watch": "连续值守对照",
    "clear": "连续值守对照/20261204",
    "fresh": "新增序列/hpwren",
    "extra": "首分钟补标/extra",
}
PARTS = ("watch", "clear", "timeline", "fresh", "extra", "train", "valid")


def sources(root, part):
    if part in FOLDERS:
        base = root / FOLDERS[part]
        path = base / "inputs.json"
    else:
        base = root / "样本库"
        path = root / "烟羽专用训练/history" / (part + ".json")
    rows = [{k: a[k] for k in ("site", "group", "stamp", "digest", "size", "file")} for a in read(path)]
    return base, rows, file_sha(path)


def decode(base, row):
    path = (base / row["file"]).resolve()
    require(path.is_relative_to(base.resolve()), "Outside source")
    raw = path.read_bytes()
    require(fingerprint(raw) == row["digest"], "Edited original")
    img = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_GRAYSCALE | cv2.IMREAD_IGNORE_ORIENTATION)
    require(img is not None and list(img.shape[1::-1]) == row["size"], "Invalid shape")
    return cv2.resize(img, (motion.W, motion.H), interpolation=cv2.INTER_AREA)


def compute(base, seq):
    history = []
    cache = {}
    out = []
    for row in seq:
        history = [x for x in history if row["stamp"] - x["stamp"] <= 390]
        cache = {x["digest"]: cache[x["digest"]] for x in history}
        old = motion.previous(history, row)
        key = row["digest"]
        cache[key] = decode(base, row)
        features = motion.measure(cache[key], [cache[o["digest"]] for o in old])
        out.append(
            dict(
                key=key,
                group=row["group"],
                stamp=row["stamp"],
                references=[o["digest"] for o in old],
                **features,
            )
        )
        history.append(row)
    return out


def extract(root, dest, workers):
    require(1 <= workers <= 4, "Invalid workers")
    dest.mkdir(mode=0o700, parents=True, exist_ok=True)
    cv2.setNumThreads(1)
    sources_by_part = {part: sources(root, part) for part in PARTS}
    keys = [x["digest"] for _, rows, _ in sources_by_part.values() for x in rows]
    require(len(keys) == len(set(keys)), "Repeated archive image")
    policy = dict(
        engine=file_sha(Path(motion.__file__)),
        cv2=cv2.__version__,
        inputs={k: v[2] for k, v in sources_by_part.items()},
    )
    lock(dest / "method.json", policy)
    jobs = []
    for part, (base, rows, _) in sources_by_part.items():
        for seq in partition(rows):
            jobs.append((base, part, seq))

    def job(t):
        base, part, seq = t
        label = fingerprint(seq[0]["group"].encode())
        path = dest / "tracks" / part / (label + ".json")
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not path.exists():
            results = compute(base, seq)
            lock(path, dict(sha=fingerprint(serialize(results)), records=results))
        else:
            for item in seq:
                original = (base / item["file"]).resolve()
                require(
                    original.is_relative_to(base.resolve()) and file_sha(original) == item["digest"],
                    "Stale archive frame",
                )
        return [part, label, file_sha(path)]

    with ThreadPoolExecutor(max_workers=workers) as pool:
        index = []
        for item in pool.map(job, jobs):
            index.append(item)
            save(dest / "progress.json", dict(completed=len(index), expected=len(jobs)))
    lock(dest / "index.json", index)


def labels(root, part):
    if part in ("watch", "clear"):
        return {}
    if part in ("fresh", "extra"):
        items = read(root / FOLDERS[part] / "truth/labels.json")
    else:
        items = read(root / "烟羽专用训练/history" / (part + ".json"))
    out = {}
    for item in items:
        if item.get("box_status", "annotated") in ("annotated", "multiple"):
            boxes = item.get("boxes") or ([item["box"]] if item.get("box") else [])
            if boxes:
                out[item["digest"]] = (boxes, item["t"])
    return out


def reference(root, part):
    if part in ("watch", "clear", "extra"):
        packet = read(root / "烟羽局部复核/locked" / part / "comparison/reference.json")
    elif part == "fresh":
        packet = read(root / "微弱烟羽定位/decisions.json")
    elif part == "timeline":
        return read(root / "烟羽专用训练/history/test.baseline.json")
    else:
        return []
    require(packet["sha"] == fingerprint(serialize(packet["records"])), "Unsealed predictions")
    return packet["records"]


def stored(root, dest, part):
    _, frames, signature = sources(root, part)
    meta = read(dest / "method.json")
    require(
        meta["engine"] == file_sha(Path(motion.__file__)) and meta["inputs"][part] == signature,
        "Stale motion cache",
    )
    points = {}
    for label, name, checksum in read(dest / "index.json"):
        if label != part:
            continue
        data = read(dest / "tracks" / part / (name + ".json"), checksum)
        require(data["sha"] == fingerprint(serialize(data["records"])), "Track hash mismatch")
        for entry in data["records"]:
            require(entry["key"] not in points, "Repeated reference")
            points[entry["key"]] = entry
    predictions = {x["key"]: x for x in reference(root, part)}
    require(
        len(points) == len(frames) and (not predictions or set(predictions) == set(points)),
        "Source mismatch",
    )
    groups = partition(frames)
    for seq in groups:
        for i, frame in enumerate(seq):
            key = frame["digest"]
            entry = points[key]
            pred = predictions.get(key, {})
            for k in ("group", "stamp"):
                require(entry[k] == frame[k] and (not pred or pred[k] == frame[k]), "Wrong source clock")
            require(
                entry["references"] == [x["digest"] for x in motion.previous(seq[:i], frame)],
                "Non-causal frame reference",
            )
    return [(points[x["digest"]], predictions.get(x["digest"], {})) for x in frames]


def center_in_target(box, targets):
    x, y, u, v = box
    return any(x <= (a + c) / 2 <= u and y <= (b + d) / 2 <= v for a, b, c, d in targets)


def packet(part, entry, proposal):
    more = motion.advice(entry, proposal)
    return dict(
        part=part,
        key=entry["key"],
        stamp=entry["stamp"],
        group=entry["group"],
        width=proposal[2] - proposal[0],
        box=proposal,
        **more,
    )


def aggregate(rows):
    return dict(
        frames=len(rows),
        groups=len({x["group"] for x in rows}),
        second=sum(x["second"] for x in rows),
        width_only=sum(x["width"] >= 0.32 for x in rows),
        both=sum(x["second"] and x["width"] >= 0.32 for x in rows),
        reasons=dict(Counter(t for x in rows for t in x["reasons"])),
    )


def episodes(rows):
    chunks = []
    for x in rows:
        if (
            not chunks
            or chunks[-1][-1]["group"] != x["group"]
            or x["stamp"] - chunks[-1][-1]["stamp"] > 300
        ):
            chunks.append([])
        chunks[-1].append(x)
    return [
        dict(
            start=seq[0]["stamp"],
            end=seq[-1]["stamp"],
            first=seq[0]["second"],
            delay=next((x["stamp"] - seq[0]["stamp"] for x in seq if x["second"]), None),
            **aggregate(seq),
        )
        for seq in chunks
    ]


def evaluate(root, dest):
    lock(
        dest / "scoring.json",
        dict(
            code=file_sha(Path(__file__)),
            decision={k: fingerprint(serialize(reference(root, k))) for k in PARTS},
            annotations={k: fingerprint(serialize(labels(root, k))) for k in PARTS},
        ),
    )
    predictions = []
    truth = []
    summary = {}
    for part in PARTS:
        frames = stored(root, dest, part)
        cases = labels(root, part)
        for entry, base in frames:
            boxes, t = cases.get(entry["key"], ([], None))
            # Pass only the existing proposal through the operational decision path.
            if base.get("dual"):
                proposal = base["dual"]
                predictions.append(
                    dict(
                        packet(part, entry, proposal),
                        alarm=base.get("alarm"),
                        centered=center_in_target(proposal, boxes) if boxes else None,
                    )
                )
            if boxes:
                # Annotation-conditioned stress test only. It cannot score detection.
                box = max(boxes, key=lambda b: (b[2] - b[0]) * (b[3] - b[1]))
                truth.append(dict(packet(part, entry, box), t=t))
        summary[part] = dict(states=dict(Counter(x["state"] for x, _ in frames)))
    watch = [x for x in predictions if x["part"] in ("watch", "clear") and x["alarm"]]
    require(len(watch) == 41, "Wrong alarm cohort")
    history = [x for x in truth if x["part"] not in ("train", "valid")]
    wide = [x for x in truth if x["width"] >= 0.15]
    broad = [x for x in truth if x["width"] >= 0.32]
    aligned = [x for x in predictions if x["centered"]]
    summary.update(
        alarm=aggregate(watch),
        episodes=episodes(watch),
        historical_candidates=aggregate(aligned),
        historical_alarms=aggregate([x for x in aligned if x["alarm"]]),
        labeled_diagnostic=aggregate(history),
        first_minute=aggregate([x for x in history if 0 <= x["t"] <= 60]),
        wide_diagnostic=aggregate(wide),
        broad_diagnostic=aggregate(broad),
    )
    lock(dest / "predictions.json", predictions)
    lock(dest / "diagnostic.json", truth)
    lock(dest / "summary.json", summary)
    return summary


def anchor_score(root, dest):
    """Score only after the full-view candidate files have been frozen."""
    work = dest / "anchors"
    ref = read(dest / "predictions.json")
    frames = {k: read(work / (k + ".json")) for k in PARTS[:5]}
    lock(work / "answers.json", {k: file_sha(work / (k + ".json")) for k in frames})
    stats = {}
    for k, data in frames.items():
        truth = labels(root, k)
        requests = [x for x in data if x["point"]]
        stats[k] = dict(
            total=len(data),
            skip=dict(Counter(x["skip"] for x in data if x["skip"])),
            points=len(requests),
            episodes=len(episodes([dict(x, second=True, width=0, reasons=[]) for x in requests])),
        )

        def inside(x, boxes):
            point = x["point"]
            return point and any(a <= point["x"] <= c and b <= point["y"] <= d for a, b, c, d in boxes)

        if truth:
            matched = [x for x in requests if inside(x, truth.get(x["key"], ([], None))[0])]
            stats[k].update(
                labeled=len(truth),
                matched=len(matched),
                views=len({x["group"] for x in matched}),
                early=sum(t <= 60 for _, t in truth.values()),
                early_match=sum(truth[x["key"]][1] <= 60 for x in matched),
            )
        else:
            # Retrospective spatial correspondence, never passed into image search.
            small = [x for x in ref if x["part"] == k and x["alarm"] and x["width"] < 0.15]
            if small:
                first = small[0]
                prior = [
                    x["stamp"]
                    for x in requests
                    if 0 < first["stamp"] - x["stamp"] <= 1200
                    and x["group"] == first["group"]
                    and inside(x, [first["box"]])
                ]
                stats[k].update(first_small_alarm=first["stamp"], previous_points=prior)
    lock(work / "scores.json", stats)
    return stats


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("dest", type=Path)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--anchors", action="store_true")
    args = parser.parse_args()
    extract(args.root, args.dest, args.workers)
    result = evaluate(args.root, args.dest)
    if args.anchors:
        from scripts.fire_cloudmotion_anchor import search

        search(args.root, args.dest, args.workers)
        anchor_score(args.root, args.dest)
    print(
        "Existing alerts",
        result["alarm"],
        "aligned historical predictions",
        result["historical_candidates"],
    )


if __name__ == "__main__":
    main()

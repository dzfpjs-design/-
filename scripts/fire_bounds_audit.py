"""Post-lock audit for source clocks, original pixels and available localization headroom."""

import argparse
from collections import Counter
from pathlib import Path

from scripts.fire_bounds_eval import PARTS, TRUTH, LABELS, baseline
from scripts.fire_focus_scan import archive, data, images_only, pin, source
from scripts.fire_onset import lock, read, require
from scripts.fire_onset_rank import iou


def verify_cache(root, dest, part):
    base, raw = source(root, part)
    rows = images_only(raw)
    folder = dest / part
    meta = read(folder / "ready.json")
    require(meta["input"] == pin(rows), "Unrecognized source order")
    fp = folder / "crops/index.json"
    require(meta["crops"] == data.file_sha(fp), "Patch index changed")
    cached = {item["key"]: item for item in read(fp)}
    frames = Counter()
    for seq in data.partition(rows):
        result = archive(folder / "scan", seq)
        for i, (x, info) in enumerate(zip(seq, result, strict=True)):
            key = x["digest"]
            path = (base / x["file"]).resolve()
            require(path.is_relative_to(base.resolve()) and data.file_sha(path) == key, "Original changed")
            require(
                info["refs"] == data.prior(seq, i)
                and info["stamp"] == x["stamp"]
                and info["group"] == x["group"],
                "Non-causal or inconsistent input",
            )
            frames[info["state"]] += 1
            if info["peaks"]:
                item = cached.pop(key)
                f = (folder / "crops" / item["file"]).resolve()
                require(
                    f.is_relative_to((folder / "crops").resolve())
                    and item["record"] == pin(info)
                    and data.file_sha(f) == item["sha"],
                    "Broken crop chain",
                )
    require(not cached, "Orphaned cached images")
    return raw, dict(states=dict(frames), frames=len(rows), views=len({x["group"] for x in rows}))


def early_coverage(rows, labels):
    counts = Counter()
    for row, truth in zip(rows, labels, strict=True):
        require(row["key"] == truth["digest"], "Misaligned annotations")
        if truth["box_status"] not in ("annotated", "multiple") or not 0 <= truth["t"] <= 60:
            continue
        targets = truth.get("boxes") or [truth["box"]]

        def hit(b):
            return int(bool(b and any(iou(b, t) >= 0.5 for t in targets)))

        boxes = [c["box"] for c in row["candidates"]]
        counts["labeled"] += 1
        counts["no_geometry"] += int(not boxes)
        counts["any_refinement"] += int(any(hit(b) for b in boxes))
        counts["best_before_threshold"] += hit(boxes[0] if boxes else None)
        counts["above_threshold"] += hit(row["plain"])
        counts["accepted_uncertainty"] += hit(row["guarded"])
    return dict(counts)


def audit(root, dest):
    pins = read(dest / "forecasts.json")
    require(set(pins) == set(PARTS), "Incomplete sealed forecasts")
    seen = set()
    dates = set()
    summary = {}
    for part in ("train", "valid", *PARTS):
        rows, item = verify_cache(root, dest, part)
        ids = {x["digest"] for x in rows}
        days = {x["group"][:8] for x in rows}
        require(not seen & ids and not dates & days, "Repeated day or image")
        seen.update(ids)
        dates.update(days)
        if part in PARTS:
            detector = baseline(root, part)
            out = read(dest / part / "supplements.json")
            packet = read(dest / part / "bounds.json")
            require(packet["sha"] == pins[part] == pin(packet["records"]), "Prediction digest mismatch")
            for base, pred in zip(detector, out, strict=True):
                require(
                    base["key"] == pred["key"]
                    and base.get("alarm") == pred["alarm"]
                    and base.get("review") == pred["review"]
                    and (not base["dual"] or base["dual"] == pred["plain"] == pred["guarded"]),
                    "Existing alert replaced",
                )
            if part in ("timeline", "fresh", "extra"):
                labels = (
                    rows
                    if part == "timeline"
                    else read(root / "新增序列/hpwren/truth/labels.json", LABELS)
                    if part == "fresh"
                    else read(root / "首分钟补标/extra/truth/labels.json", TRUTH)
                )
                item["first_minute"] = early_coverage(packet["records"], labels)
                item["label_hash"] = pin(labels)
            item["reference_hash"] = pin(detector)
        summary[part] = item
    lock(
        dest / "audit.json",
        dict(
            parts=summary,
            frames=len(seen),
            dates=len(dates),
            file=data.file_sha(Path(__file__)),
            frozen=pin(read(dest / "fit/frozen.json")),
        ),
    )
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("dest", type=Path)
    args = parser.parse_args()
    print({k: v["frames"] for k, v in audit(args.root, args.dest).items()})

"""Compare the same grid locations across time and against existing development labels."""
import argparse
from collections import defaultdict
import json
import os
from pathlib import Path

import numpy as np

from scripts import fire_sage_control as control, fire_sage_score as scoring
from scripts.fire_joint_archive import CAMERAS, read, require
from scripts.fire_sage import CA_PIN, FR50_PIN, box
from scripts.fire_blind_infer import freeze


HISTORY = "9745f505672c30080dbe2866d6e0afaba05ca8e7d3bee75dbca3d1b18bfaa28d"


def labels(root):
    ca = json.loads(read(control.inputs(root, "window"), pin=CA_PIN))
    french = control.inputs(root, "france50")
    inputs = json.loads(read(french, pin=FR50_PIN))
    boxes = json.loads(read(french.parent / "labels.json", pin=scoring.LABELS))
    index = {}
    for row in ca:
        key = ("window", row["group"], row["stamp"])
        require(key not in index, "Duplicate development key")
        index[key] = (row["digest"], row["t"], row["box_status"], row.get("box"))
    for frame, label in zip(inputs, boxes, strict=True):
        require(frame["digest"] == label["digest"], "Wrong reference")
        if frame["target"]:
            key = ("france50", frame["group"], frame["stamp"])
            require(key not in index and len(label["boxes"]) == 1, "Ambiguous reference")
            index[key] = (frame["digest"], None, "annotated", label["boxes"][0])
    return index


def compare(row, gt=None, predecessor=None):
    require(type(row["gap"]) is int and 48 <= row["gap"] <= 72, "Wrong observation interval")
    real = set(control.regions(row["actual"]))
    still = set(control.regions(row["still"]))
    peak = int(np.argmax(row["actual"]))
    stable = real & still
    new = real - still
    hits = dict(actual=real, still=still, common=stable, residual=new)
    if predecessor is not None:
        require((predecessor["source"], predecessor["group"], predecessor["stamp"], predecessor["current"]) ==
                (row["source"], row["group"], row["stamp"] - row["gap"], row["previous"]), "Wrong history")
        hits["new_since_prior"] = real - set(control.regions(predecessor["actual"]))
    stats = dict(exact=row["gap"] == 60, peak_still=bool(real) and peak in still,
                 same_peak=bool(real and still) and peak == int(np.argmax(row["still"])),
                 peak=int(peak) if real else None, prior=predecessor is not None)
    for method, indices in hits.items():
        stats[method] = dict(tiles=len(indices), response=bool(indices))
        if gt is not None:
            stats[method]["center"] = scoring.contains_center([box(i) for i in indices], gt)
            stats[method]["top_center"] = bool(indices) and scoring.contains_center(
                [box(max(sorted(indices), key=(row["still"] if method == "still" else row["actual"]).__getitem__))], gt)
    return stats


def summarize(rows, methods=("actual", "still", "common", "residual", "new_since_prior")):
    summary = dict(count=len(rows), exact=sum(r["exact"] for r in rows.values()),
                   peak_still=sum(r["peak_still"] for r in rows.values()), same_peak=sum(r["same_peak"] for r in rows.values()))
    for method in methods:
        subset = [(group, r[method]) for group, r in rows.items() if method in r]
        counts = dict(eligible=len(subset), tiles=sum(m["tiles"] for _, m in subset),
                      responses=sum(m["response"] for _, m in subset),
                      views=len({g for (g, _), m in subset if m["response"]}))
        labeled = [(g, m) for (g, _), m in subset if "center" in m]
        if labeled:
            counts.update(labeled=len(labeled), centers=sum(m["center"] for _, m in labeled),
                          top_centers=sum(m["top_center"] for _, m in labeled),
                          centered_views=len({g for g, m in labeled if m["center"]}))
        summary[method] = counts
    return summary


def matched(rows, truth, root):
    """Count existing dual-model prompts first. No future frame may explain an earlier hint."""
    history = json.loads(read(root / "烟羽专用训练/history/test.baseline.json", pin=HISTORY))
    baseline = {(m["group"], m["stamp"]): m for m in history}
    require(len(baseline) == len(history), "Duplicate reference time")
    seen, bins = {}, defaultdict(dict)
    for row in rows:
        if row["source"] != "window":
            continue
        g, at = row["group"], row["stamp"]
        digest, offset, status, rect = truth["window", g, at]
        old = baseline[g, at]
        require(digest == row["current"] == old["key"], "Wrong reference baseline")
        previous = seen.get((g, at-row["gap"]))
        seen[g, at] = row
        if previous is None or status not in ("pre_onset", "annotated"):
            continue
        first = status == "annotated" and 0 <= offset <= 60
        gt = rect if status == "annotated" else None
        record = compare(row, gt, previous)
        current = [old["dual"]] if old["dual"] else []
        original = dict(response=bool(current), tiles=len(current))
        if gt is not None:
            hit = scoring.contains_center(current, gt)
            original.update(center=hit, top_center=hit)
        # A new grid can only be a second look when the existing path did not respond.
        for tag in (["ca", "first"] if first else ["ca"] if gt is not None else ["before"]):
            bins[tag][g, at] = dict(record, dual=original,
                assisted=original if current else record["new_since_prior"])
    return {k:summarize(v, ("dual", "actual", "new_since_prior", "assisted")) for k,v in bins.items()}


def evaluate(rows, truth):
    seen, bins, latest = {}, defaultdict(dict), {}
    for row in rows:
        src, group, at = row["source"], row["group"], row["stamp"]
        key = (src, group, at)
        require(key not in seen, "Duplicate observation")
        require((src, group) not in latest or at > latest[src, group], "Observation order changed")
        latest[src, group] = at
        seen[key] = row
        gt = None
        if src == "joint":
            offset = at - CAMERAS[group][0]
            tags = ["joint", group]
            if offset < 0:
                tags += ["joint_before", group + "_before"]
            elif offset <= 60:
                tags += ["joint_first"]
        else:
            digest, offset, status, rect = truth[key]
            require(row["current"] == digest, "Changed label assignment")
            if status == "annotated":
                require(rect is not None, "Missing reference box")
                gt = rect
                tags = ["fr" if src == "france50" else "ca"]
                if src == "window" and 0 <= offset <= 60:
                    tags.append("ca_first")
            elif status == "pre_onset":
                require(src == "window" and offset < 0, "Changed pre-onset reference")
                tags = ["ca_before"]
            else:
                tags = ["ca_unlabeled"]
        prev = seen.get((src, group, at-row["gap"]))
        record = compare(row, gt, prev)
        for tag in tags:
            bins[tag][(group, at)] = record
    report = {k: summarize(v) for k, v in bins.items()}
    for key, count in (("joint", 238), ("joint_before", 117), ("joint_first", 5), ("ca", 221),
                       ("ca_first", 33), ("ca_before", 104), ("ca_unlabeled", 12), ("fr", 37)):
        require(report[key]["count"] == count, "Wrong comparison population")
    return report


if __name__ == "__main__":
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument("archive", type=Path)
    cli.add_argument("output", type=Path)
    args = cli.parse_args()
    rows = control.run(args.root, args.archive, args.output)
    references = labels(args.root)
    report = evaluate(rows, references)
    freeze(args.output / "summary.json", report)
    freeze(args.output / "matched.json", matched(rows, references, args.root))
    print("Verified", len(rows), "paired comparisons")

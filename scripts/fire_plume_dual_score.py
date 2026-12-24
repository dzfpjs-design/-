"""First indicated location and incremental operator load. Never a field acceptance score."""
import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
import os
from pathlib import Path

from scripts import fire_plume_dual_extend as extended, fire_sage_control_score as references
from scripts.fire_blind_infer import freeze
from scripts.fire_canopy import overlap
from scripts.fire_joint_archive import CAMERAS, read, require
from scripts.fire_sage_control_days import workload
from scripts.fire_sage_control_view import REVIEW
from scripts.fire_sage_score import contains_center

ARMS = ("original", "new-near", "all-both", "new-both")


def choose(scores, previous, name):
    """Rank on the two detector outputs only. A missing predecessor does not suppress proposals."""
    require(name in ARMS, "Unknown method")
    if name == "original":
        return None
    candidates = []
    for key, grids in scores.items():
        i = int(key)
        if name.startswith("new-") and previous is not None and i in previous:
            continue
        a, b = grids["near"], grids["wide"]
        if not a or a[0] < .5:
            continue
        strength = a[0]
        if name.endswith("-both"):
            if not b or b[0] < .5 or overlap(a[1], b[1]) < .30:
                continue
            strength = min(a[0], b[0])
        candidates.append((strength, -i, a[1]))
    if not candidates:
        return None
    strength, index, region = max(candidates)
    return dict(region=region, tile=-index, score=strength)


def predict(rows, baseline):
    prior, latest = {}, {}
    decisions = []
    for row in rows:
        camera = row["source"], row["group"]
        identity = (*camera, row["at"])
        require(camera not in latest or row["at"] > latest[camera], "Bad sequence order")
        latest[camera] = row["at"]
        previous = None
        if row["previous"]:
            stamp, key = row["previous"]
            require(48 <= row["at"] - stamp <= 72 and row["key"] != key, "Wrong clock")
            old = prior.get((*camera, stamp))
            if old:
                require(old["key"] == key, "Wrong source photo")
                previous = old["tiles"] if old["previous"] else None
        else:
            require(not row["tiles"] and not row["scores"], "Response without a pair")
        prior[identity] = row
        original = None
        if row["source"] != "france50":
            fingerprint, region = baseline[identity]
            require(fingerprint == row["key"], "Mismatched temporal result")
            if region is not None:
                original = dict(region=region, tile=None, score=None)
        results = {arm:original or choose(row["scores"], previous, arm) for arm in ARMS}
        decisions.append(dict(source=camera[0], group=camera[1], at=row["at"], key=row["key"],
                              paired=row["previous"] is not None, history=previous is not None, results=results))
    return decisions


def baselines(root, joint):
    records = {}
    for r in json.loads(read(root / "烟羽专用训练/history/test.baseline.json", pin=references.HISTORY)):
        records["window", r["group"], r["stamp"]] = (r["key"], r["dual"])
    from scripts import fire_sage_watch as watch
    for part in watch.PARTS:
        for r in watch.sources.read(root, watch.sources.SOURCES[part][2])["records"]:
            require(not r["alarm"] or r["dual"], "Missing original location")
            records["day", r["group"], r["stamp"]] = (r["key"], r["dual"])
    from scripts.fire_joint_archive import camera
    for incident in json.loads(read(joint / "review.json", pin=REVIEW))["cases"]:
        for view in incident["cameras"]:
            g = view["group"]
            seq = camera(joint / "archive" / g)
            for frame, at, key in zip(view["frames"], seq.epochs, seq.hashes, strict=True):
                pred = frame["temporal"]
                require(frame["at"] == at and (not pred["response"] or pred["box"]), "Missing response")
                records["joint", g, at] = (key, pred["box"] if pred["response"] else None)
    return records


def tally(rows, name):
    seen = [r for r in rows if r["results"][name]]
    labeled = [r for r in seen if r["truth"]]
    centers = [r for r in labeled if contains_center([r["results"][name]["region"]], r["truth"])]
    hits = [r for r in labeled if overlap(r["results"][name]["region"], r["truth"]) >= .5]
    return dict(n=len(rows), prompts=len(seen), centers=len(centers), hits=len(hits),
                hit_views=len({r["group"] for r in hits}), views=len({r["group"] for r in rows}),
                responded_views=len({r["group"] for r in seen}))


def first_location(rows, name):
    """Only cameras with an annotated first minute. Start with the first available observation."""
    active = [r for r in rows if r["results"][name] and r["offset"] <= 60]
    if not active:
        return "missed"
    first = active[0]
    if first["offset"] < 0:
        return "early"
    if not first["truth"]:
        return "unlabeled"
    if overlap(first["results"][name]["region"], first["truth"]) < .5:
        return "wrong"
    return "at_60" if first["offset"] == 60 else "before_60"


def assess(rows, labels, arm):
    groups, bins, days, joint = defaultdict(list), defaultdict(list), [], defaultdict(list)
    for item in rows:
        src, g, at = item["source"], item["group"], item["at"]
        seen = bool(item["results"][arm])
        if src == "day":
            days.append(dict(group=g, stamp=at, reported=seen, base=bool(item["results"]["original"])))
        elif src == "joint":
            if seen:
                joint[g].append(at - CAMERAS[g][0])
        else:
            key, t, status, truth = labels[src, g, at]
            require(key == item["key"], "Label association changed")
            row = dict(item, offset=t, truth=truth if status == "annotated" else None)
            if src == "france50":
                bins["france"].append(row)
                continue
            groups[g].append(row)
            if status == "annotated":
                bins["all"].append(row)
                if 0 <= t <= 60:
                    bins["first"].append(row)
                    if row["history"]:
                        bins["first_with_history"].append(row)
            elif status == "pre_onset":
                require(t < 0, "Invalid onset")
                bins["before"].append(row)
                if row["history"] and -300 <= t:
                    bins["recent_with_history"].append(row)
            else:
                bins["unknown"].append(row)
    views = sorted({r["group"] for r in bins["first"]})
    first = {g:first_location(groups[g], arm) for g in views}
    counts = {k:tally(v, arm) for k,v in bins.items()}
    require(len(views) == 20 and len(bins["first"]) == 34 and len(bins["before"]) == 867
            and len(bins["france"]) == 37 and len(days) == 2880, "Unexpected comparison set")
    return dict(counts=counts, first=dict(Counter(first.values())), by_view=first, days=workload(days),
                joint={g:dict(first_s=stamps[0] if stamps else None, n=len(stamps),
                              early=sum(s < 0 for s in stamps)) for g in CAMERAS for stamps in (joint[g],)})


def evaluate(root, joint, old, archive, output):
    rows = extended.extend(root, joint, old, archive, output)
    results = predict(rows, baselines(root, joint))
    baseline = sha256((output / "complete.json").read_bytes()).hexdigest()
    predictions = freeze(output / "selected.json", dict(inputs=baseline, decisions=results))
    labels = references.labels(root)
    methods = {name:assess(results, labels, name) for name in ARMS}
    report = dict(predictions=predictions, methods=methods, acceptance=False, field_evidence=False,
                  added_independent_events=0, false_alarm_rate=None)
    freeze(output / "score.json", report)
    return report


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("root", "joint", "old", "archive", "output"):
        parser.add_argument(arg, type=Path)
    parser.add_argument("--workers", type=int, default=0)
    args = vars(parser.parse_args())
    workers = args.pop("workers")
    if workers:
        extended.extend(**args, workers=workers)
    out = evaluate(**args)
    for key, summary in out["methods"].items():
        print(key, summary["counts"]["first"], summary["first"], summary["days"])

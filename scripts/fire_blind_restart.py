"""Development-only matched windows for cold camera starts. No holdout input option."""

import argparse
from collections import Counter
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path

from scripts import fire_blind_compare as compare, fire_blind_infer as infer
from scripts.fire_blind_infer import check, digest, freeze
from scripts.fire_blind_time import difference

RULE = "reset-first-annotation-or-control-midpoint-inclusive-60-v1"


def cut(sequence, label):
    """Select without predictions. Preserve unlabeled captures inside the period."""
    check(sequence.video is None)
    times = sequence.epochs
    check(list(times) == sorted(label["frames"]))
    if label["kind"] == "interference":
        start = len(times) // 2
    else:
        check(label["kind"] == "smoke")
        start = next(i for i, t in enumerate(times) if label["frames"][t][0] == "smoke")
    end = next(
        (i for i, t in enumerate(times) if difference(t, times[start]) > 60), len(times)
    )
    part = slice(start, end)
    short = replace(
        sequence,
        epochs=times[part],
        files=sequence.files[part],
        hashes=sequence.hashes[part],
    )
    subset = {**label, "frames": {t: label["frames"][t] for t in short.epochs}}
    return short, subset


def matched(warm, cold, labels):
    """Evaluate the exact same images; no hiding periods when a method has no history."""
    check(warm.keys() == cold.keys() == labels.keys())
    result = {}
    for key, info in labels.items():
        reference = {r["epoch"]: r for r in warm[key]}
        scope = cold[key]
        check([r["epoch"] for r in scope] == sorted(info["frames"]))
        check(scope[0]["smokeynet"] is None)
        pairs = []
        for current in scope:
            t = current["epoch"]
            baseline = reference[t]
            verdict, boxes, pin = info["frames"][t]
            check(current["sha256"] == baseline["sha256"] == pin)
            check(
                current["yolo11n"] == baseline["yolo11n"],
                "Single frame result changed across resets",
            )
            if verdict not in ("smoke", "interference"):
                continue
            pairs.append((baseline, current, boxes))
        check(pairs)
        by_arm = {}
        for arm in infer.ARMS:
            decisions = []
            for side in (0, 1):
                hits = [compare.match(row[side][arm], row[2]) for row in pairs]
                decisions.append(
                    dict(
                        available=any(h is not None for h in hits),
                        **{
                            k: any(h and h[i] for h in hits)
                            for i, k in enumerate(compare.MEASURES)
                        },
                    )
                )
            by_arm[arm] = dict(warm=decisions[0], cold=decisions[1])
        result[key] = dict(kind=info["kind"], frames=len(pairs), arms=by_arm)
    return result


def summary(records, kind):
    cases = [c for c in records.values() if c["kind"] == kind]
    table = {}
    for arm in infer.ARMS:
        metrics = {}
        for name in ("available", *compare.MEASURES):
            if kind == "interference" and name not in ("available", "response"):
                continue
            counts = Counter()
            for case in cases:
                ref = case["arms"][arm]
                a, b = ref["warm"][name], ref["cold"][name]
                counts.update(
                    warm=int(a),
                    cold=int(b),
                    lost=int(a and not b),
                    gained=int(b and not a),
                )
            metrics[name] = counts
        table[arm] = metrics
    return dict(views=len(cases), frames=sum(c["frames"] for c in cases), arms=table)


def run(root, continuous, reset, workers, prepare_only=False):
    # The two replay jobs may run in parallel, but no scores are issued until both close.
    plan_path = continuous / "plan.json"
    check(not plan_path.is_symlink())
    plan = json.loads(plan_path.read_bytes())
    check(
        plan["binding"] == {"mode": "development"}
        and plan["recipe"] == infer.recipe(False)
    )
    labels = compare.history_labels(root)
    sources = infer.development(root)
    check(
        [s.identity() for s in sorted(sources, key=lambda s: s.key)] == plan["inputs"]
    )
    clips, subset = [], {}
    for sequence in sources:
        info = labels[sequence.key]
        if info["kind"] == "unmarked":
            continue
        short, selected = cut(sequence, info)
        clips.append(short)
        subset[short.key] = selected
    binding = dict(
        mode="development",
        rule=RULE,
        continuous_plan=digest(plan),
        labels=digest(subset),
        script=sha256(Path(__file__).read_bytes()).hexdigest(),
    )
    index, cold = infer.replay(reset, root, clips, binding, workers)
    if prepare_only:
        return index
    # Revalidate the original data and every row, including prior checkpoint files.
    check(
        (continuous / "comparison.json").is_file(), "Unfinished continuous observations"
    )
    result = compare.compare(root, continuous, workers)
    check(result["mode"] == "development" and not result["acceptance"])
    scored = compare.score(cold, subset, "development")
    pin = json.loads((continuous / "index.json").read_bytes())
    check(pin["run"] == digest(plan) and digest(pin) == result["index"])
    warm = {
        s.key: infer.cached(continuous, s, pin["run"])
        for s in sources
        if s.key in subset
    }
    check(all(digest(v) == pin["views"][k] for k, v in warm.items()))
    detail = matched(warm, cold, subset)
    positive = summary(detail, "smoke")
    for arm in infer.ARMS:
        for name, values in positive["arms"][arm].items():
            check(values["warm"] == result["first_minute"]["all"][arm][name])
            check(values["cold"] == scored["first_minute"]["all"][arm][name])
    report = dict(
        index=index,
        binding=binding,
        continuous=digest(result),
        positive=positive,
        controls=summary(detail, "interference"),
        detail=detail,
        unmarked=len(sources) - len(clips),
        field_evidence=False,
        acceptance=False,
        independent_fires=None,
    )
    return freeze(reset / "restart.json", report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("root", "continuous", "reset"):
        parser.add_argument(key, type=Path)
    parser.add_argument("--workers", type=int, default=2, choices=range(1, 9))
    parser.add_argument("--prepare-only", action="store_true")
    print(run(**vars(parser.parse_args())))

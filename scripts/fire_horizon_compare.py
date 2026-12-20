"""Replay the four prespecified training/calibration combinations; hold current alarms fixed."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path

from scripts import fire_still_triple as support
from scripts.fire_archive_clips import read
from scripts.fire_blind_infer import check, freeze

BETWEEN = "f660d82f8b8084108b27f1b531efdab9a04ba70fe543e0f470a69ec62fd0692c"
REPLAY = "8611de1f2ed06f74356382bb3aef33c5cae700ecb7495932f9af66d12c673679"
OLD = "97c04c50aa1d22048b4b63fe87a606825dd9687d34c70530f564ed5891cda23a"
OLD_WATCH = "45f0c1f081cbb9cbf9ad502132c61a52ab64799704420a7385a0bc5d3c11ffc2"


def rebuild(root, folder, older):
    """Run separately in the original ONNX environment. The four-arm comparison is CPU-only."""
    _, folds = support.single(older / "同日起点复测/单帧预测", support.PINS)
    records = support.raw(root, older, folds)
    check(len(records) == 4318)
    return freeze(folder / "互证原框.json", records)


def decide(hypothesis, proposals, threshold):
    from scripts import fire_still_assess as assess

    signal = dict(hypothesis, prompt=hypothesis["logit"] > threshold)
    pair = assess.pair.decide(**proposals)
    strict = support.strict(signal, **proposals)
    return assess.decide(signal, pair, strict)


def net_changes(before, after):
    check(before.keys() == after.keys())
    return dict(
        won=sum(not before[k] and after[k] for k in before),
        lost=sum(before[k] and not after[k] for k in before),
        retained=sum(before[k] and after[k] for k in before),
    )


def outcomes(traces, boxes, current, labels):
    """Pair each outcome by episode or exposure, not by a difference between two totals."""
    from scripts import fire_still_assess as assess

    flags = {}
    for method in ("single", "strict", "plus_strict", "any_with_strict"):
        for measure in ("response", "covered", "iou50"):
            flags["minute_" + method + "_" + measure] = {
                g["id"]: any(row["hits"][method][measure] for row in g["rows"])
                for g in traces
                if not g["control"]
            }
    for key, truth in labels.items():
        if truth is None:
            continue
        for name in ("strict", "single", "confirmed", "agreement"):
            box = boxes[key][name]
            for arm, b in ((name, box), ("plus_" + name, current[key] or box)):
                what, valid = (
                    ("located", assess.matches(b, truth)["iou50"])
                    if truth
                    else ("unwanted", bool(b))
                )
                flags.setdefault(what + "_" + arm, {})[key] = valid
    return flags


def timeline(observations, decisions):
    from scripts import fire_still_assess as assess, fire_still_cost as cost

    samples = [dict(r, proposals=decisions[r["key"]]) for r in observations]
    result = {a: cost.demand(samples, a) for a in ("existing", *assess.ARMS)}
    rows = [
        dict(r, reported=bool(r["base"] or r["proposals"]["strict"])) for r in samples
    ]
    added = [
        dict(start=e["start"], end=e["end"], frames=e["frames"])
        for e in cost.loc.episodes(rows)
        if not e["had_base"]
    ]
    return result, added


def compare(root, previous, older, folder):
    from scripts import (
        fire_still_assess as assess,
        fire_horizon_replay as candidate,
        fire_still_cost as cost,
    )

    original = older / "同日起点复测"
    prior = json.loads(read(original / "单帧比较.json", OLD))
    earlier = json.loads(read(original / "连续负担.json", OLD_WATCH))
    baseline = json.loads(read(original / "原模型/baseline.json", assess.BASELINE))[
        "rows"
    ]
    old, _ = assess.choices(original)
    new, plan = candidate.load(folder / "回放", REPLAY)
    raw = json.loads(read(folder / "互证原框.json", BETWEEN))
    check(old.keys() == new.keys() and all(old[k].keys() == new[k].keys() for k in old))
    check(set(raw) == set().union(*(old[k] for k in support.LENGTHS)))
    check(new["france"].keys() == baseline.keys())
    paired = cost.observations(root, original, old)
    labels = {key: boxes for key, _, boxes in assess.france.references(root)}
    check(baseline.keys() == labels.keys())
    metrics = {}
    cohorts = {}
    for model, parts in (("old", old), ("new", new)):
        samples = {k: r for split in support.LENGTHS for k, r in parts[split].items()}
        for gate in ("background", "limit"):
            name = model + "_" + gate
            cut = plan["calibration"][model][gate]
            proposals = {k: decide(samples[k], raw[k], cut) for k in raw}
            if name in ("old_background", "new_limit"):
                check(
                    all(
                        bool(x["single"]) == samples[k]["prompt"]
                        for k, x in proposals.items()
                    )
                )
            # Freeze predictions before joining anyone's labels.
            receipt = freeze(
                folder / (name + ".json"),
                dict(
                    raw=BETWEEN,
                    features=REPLAY,
                    arm=name,
                    threshold=cut,
                    predictions=proposals,
                    field_evidence=False,
                    acceptance=False,
                ),
            )
            smoke, traces = assess.windows(root, previous, proposals)
            abroad = assess.external(root, proposals, baseline)
            days, extras = timeline(paired, proposals)
            if name == "old_background":
                check(
                    smoke == prior["smoke"]
                    and abroad == prior["external"]
                    and traces == prior["groups"]
                )
                check(days == earlier["watch"])
            cohorts[name] = outcomes(traces, proposals, baseline, labels)
            metrics[name] = dict(
                cut=cut,
                smoke=smoke,
                foreign=abroad,
                watch=days,
                periods=extras,
                pin=receipt,
            )
            print(
                name,
                smoke["all"]["arms"]["strict"],
                abroad["negative"]["arms"]["strict"]["response"],
                days["strict"]["new_periods"],
                flush=True,
            )
    changes = {
        name: {
            m: net_changes(cohorts["old_background"][m], y) for m, y in values.items()
        }
        for name, values in cohorts.items()
    }
    return freeze(
        folder / "四组比较.json",
        dict(
            code=sha256(Path(__file__).read_bytes()).hexdigest(),
            previous=OLD,
            raw=BETWEEN,
            calibration=plan["calibration"],
            metrics=metrics,
            changes=changes,
            field_evidence=False,
            acceptance=False,
            deploy=False,
            independent_fires=None,
        ),
    )


if __name__ == "__main__":
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    for k in ("root", "previous", "older", "folder"):
        cli.add_argument(k, type=Path)
    cli.add_argument("--raw-only", action="store_true")
    options = cli.parse_args()
    if options.raw_only:
        print(rebuild(options.root, options.folder, options.older))
    else:
        print(compare(options.root, options.previous, options.older, options.folder))

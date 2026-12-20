"""Offline spatial corroboration on exposed cases. No change to alerts or dispatch."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path

from generic_agents.fire_watch_focus import compact
from generic_agents.smoke_sequence import _aligned, _unit, _box
from scripts import fire_bench as bench, fire_opening_score as opening
from scripts import fire_agreement_controls as controls, fire_canopy_score as canopy
from scripts.fire_blind_infer import check, digest, freeze
from scripts.fire_opening_burden import weak

ARMS = ("original", "score", "same_area")
COMPONENTS = (("primary", "pbox", 0.2), ("secondary", "sbox", 0.5))


def rows(root, prior):
    """Use previously frozen decisions. Do not fill missing scores from a new run."""
    for name, folder in [("france", "法国"), ("projectx", "原片")]:
        loaded = opening.load(prior / folder, prior / (folder + "判读"), name)
        for key, item in loaded.items():
            d = item["decisions"]
            base, main = d["temporal"], d["yolo11n"]
            check(
                bool(base["box"]) == base["response"]
                and (not base["alarm"] or base["response"])
            )
            yield dict(
                part=name,
                key=key,
                path=item["path"],
                stamp=item["stamp"],
                primary=main["score"],
                secondary=base["secondary"],
                pbox=main["box"],
                sbox=None,
                expert=d["raccoon"]["box"],
                alarm=base["alarm"],
                base=base["box"],
            )
    timed, _ = canopy.archive.join(root)
    for part in canopy.net.EVENTS:
        old = [r for r in timed if r["part"] == part]
        top = canopy.policy.load(root, "raccoon", part, canopy.PINS["raccoon"][part])
        for r, forecast in zip(old, top, strict=True):
            check(forecast["digest"] == r["key"])
            yield dict(
                **r,
                path=root / r["file"],
                primary=r["score"],
                secondary=r["aux"],
                pbox=None,
                sbox=r.get("aux_box"),
                expert=controls.expert(forecast["boxes"]),
            )
    yield from controls.load(root)


def eligible(row):
    p, s = row["primary"], row["secondary"]
    check(_unit(p) and (s is None or _unit(s)))
    check(not row["alarm"] or bool(row["base"]))
    return not row["base"] and bool(row["expert"]) and weak(p, s)


def components(row):
    if eligible(row):
        for name, tag, minimum in COMPONENTS:
            score = row[name]
            if score is not None and score >= minimum:
                yield name, tag


def choose(row):
    # Never move a pre-existing cue, prefer no supplementary cue to a vague one.
    if row["base"]:
        return dict.fromkeys(ARMS, row["base"])
    proposal = row["expert"] if eligible(row) else None
    target = compact(proposal)
    confirmed = target and any(
        box and _aligned(box, target, 0.5)
        for box in (compact(row[key]) for _, key in components(row))
    )
    return dict(original=None, score=proposal, same_area=target if confirmed else None)


def targets(data):
    jobs = {}
    for row in data:
        for name, tag in components(row):
            if row[tag] is None:
                key = row["key"], name
                check(row["path"] is not None)
                if key in jobs:
                    check(jobs[key][name] == row[name])
                jobs[key] = row
    return jobs


def recover(data, folder):
    jobs = targets(data)
    config = dict(primary=bench.PRIMARY, secondary=bench.SECONDARY)
    need = [[h, k, r[k]] for (h, k), r in sorted(jobs.items())]
    plan = dict(models=config, requests=need, acceptance=False, field_evidence=False)
    folder.mkdir(parents=True, exist_ok=True)
    freeze(folder / "plan.json", plan)
    tag = digest(plan)
    detector = None
    results = {}
    rejected = []
    for i, (key, name, score) in enumerate(need):
        path = folder / f"{i:04d}.json"
        signature = digest([tag, key, name, score])
        if not path.exists():
            if detector is None:
                detector = bench.SmokeDetector(
                    os.environ["GA_SMOKE_PRIMARY_ONNX"],
                    os.environ["GA_SMOKE_SECONDARY_ONNX"],
                    primary_sha256=bench.PRIMARY,
                    secondary_sha256=bench.SECONDARY,
                )
            photo = jobs[key, name]["path"]
            check(photo.is_file() and not photo.is_symlink())
            raw = photo.read_bytes()
            check(sha256(raw).hexdigest() == key, "Image changed")
            observed, box = getattr(detector, name)(bench._decode(raw))
            record = dict(score=observed, box=box if observed == score else None)
            freeze(path, dict(record=record, checksum=digest([signature, record])))
        check(not path.is_symlink())
        item = json.loads(path.read_bytes())
        record = item["record"]
        check(
            item["checksum"] == digest([signature, record]) and _unit(record["score"]),
            "Invalid recovery",
        )
        if record["score"] != score:
            check(record["box"] is None)
            rejected.append(
                dict(
                    index=i,
                    part=jobs[key, name]["part"],
                    model=name,
                    observed=record["score"],
                )
            )
        else:
            check(_box(record["box"]), "Invalid recovered box")
        results[key, name] = record["box"]
    for row in data:
        for name, field in components(row):
            if row[field] is None:
                row[field] = results[row["key"], name]
    index = dict(
        plan=tag,
        boxes=digest([results[k] for k in sorted(results)]),
        count=len(results),
        rejected=rejected,
    )
    freeze(folder / "index.json", index)
    return index


RECOVERED = "a8e82b8261f36c97df875bf39cada49327f56c01594ff8d24c858adde955a71e"


def french_summary(views):
    report = {}
    for arm in ARMS:
        scores = [opening.evaluate(view["points"], arm) for view in views]
        first = [s["precise"] for s in scores]
        if arm == "original":
            reference = first
        gains = [
            t - x
            for t, x in zip(reference, first, strict=True)
            if t is not None and x is not None and x < t
        ]
        check(
            all(
                t is None or (x is not None and x <= t)
                for t, x in zip(reference, first, strict=True)
            )
        )
        report[arm] = dict(
            views=len(first),
            hit=sum(x is not None for x in first),
            earlier=len(gains),
            seconds_saved=sorted(gains),
            **{
                k: sum(s[k] for s in scores)
                for k in (
                    "pre",
                    "pre_count",
                    "matched",
                    "proposals",
                    "initial",
                    "no_prior",
                )
            },
        )
    return report


def french(rows, root, prior):
    from scripts import fire_opening_overlap as dates

    folder = prior / "法国"
    by_hash = {
        r["key"]: dict(
            stamp=r["stamp"],
            decisions={
                k: dict(response=bool(box), box=box) for k, box in r["outputs"].items()
            },
        )
        for r in rows
    }
    views = opening.french_views(folder, by_hash)
    inventory = dates.french.read(folder, "inventory", dates.french.INVENTORY)
    _, remaining = dates.overlap(inventory["groups"], dates.previous(root))
    subset = [view for view in views if view["key"] in remaining]
    check(
        len(subset) == len(remaining)
        and sum(len(v["points"]) for v in views) == len(rows)
    )
    return dict(all=french_summary(views), other_dates=french_summary(subset))


def frequency(rows):
    out = dict(frames=len(rows), alarms=sum(r["alarm"] for r in rows))
    for arm in ARMS:
        out[arm] = sum(bool(r["outputs"][arm]) for r in rows)
    return out


def workload(rows):
    # Unknown labels are never negative examples. New cues may also bridge old spans.
    result = frequency(rows)
    for arm in ARMS:
        spans = canopy.episodes(
            [
                dict(r, group=(r["part"], r["group"]), reported=bool(r["outputs"][arm]))
                for r in rows
            ]
        )
        result[arm + "_episodes"] = len(spans)
        result[arm + "_added"] = sum(not s["had_base"] for s in spans)
    return result


def timeline(rows):
    out = {}
    for arm in ARMS:
        measured = canopy.archive.measure(
            [dict(r, cue=r["outputs"][arm]) for r in rows], "cue"
        )
        out[arm] = dict(
            strict=measured["strict"],
            by_60=len(measured["early"]),
            before_60=sum(t < 60 for t in measured["early"].values()),
            any_time=len(measured["first"]),
            prior=measured["prior_groups"],
            matched=measured["correct"],
            proposals=measured["frames"],
        )
    out["marked_views"] = len({r["group"] for r in rows if r["truth"]})
    return out


def singles(rows):
    result = {}
    for name, flag in (("smoke", True), ("negative", False), ("unknown", None)):
        items = [
            r
            for r in rows
            if (None if r["truth"] is None else bool(r["truth"])) is flag
        ]
        result[name] = frequency(items)
        if flag:
            for arm in ARMS:
                result[name][arm + "_matched"] = sum(
                    any(_aligned(box, b, 0.5) for b in r["truth"])
                    for r in items
                    if (box := r["outputs"][arm])
                )
    return result


def run(root, prior, out):
    data = list(rows(root, prior))
    restoration = recover(data, out / "补框")
    check(
        digest(restoration) == RECOVERED,
        "Reproduction changed. Keep the frozen scores separate.",
    )
    for r in data:
        r["outputs"] = choose(r)
    cameras = [r for r in data if r["part"] in controls.COUNTS]
    single = [r for r in data if r["part"].startswith("fr-")]
    clocked = [r for r in data if r["part"] in canopy.net.EVENTS]
    fr = [r for r in data if r["part"] == "france"]
    video = [r for r in data if r["part"] == "projectx"]
    check(
        [len(items) for items in (cameras, single, clocked, fr, video)]
        == [10798, 1230, 1887, 584, 1552]
    )
    source = digest(
        [
            {k: v for k, v in r.items() if k not in ("path", "outputs", "file")}
            for r in data
        ]
    )
    results = dict(
        acceptance=False,
        field_evidence=False,
        independent_fires=None,
        source=source,
        scorer=sha256(Path(__file__).read_bytes()).hexdigest(),
        recovered=RECOVERED,
        baseline=opening.PINS,
        france=french(fr, root, prior),
        timeline=timeline(clocked),
        projectx=frequency(video),
        single=singles(single),
        continuous=workload(cameras),
        days=workload([r for r in cameras if r["part"] in ("clear", "watch")]),
        parts={
            part: frequency([r for r in data if r["part"] == part])
            for part in sorted({r["part"] for r in data})
        },
    )
    freeze(out / "同图对照.json", results)
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("root", "prior", "out"):
        parser.add_argument(key, type=Path)
    args = parser.parse_args()
    summary = run(args.root, args.prior, args.out)
    print("Development only", summary["continuous"])

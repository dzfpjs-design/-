"""Measure one ranked hint per quiet image. No operational readers or event writes."""

from pathlib import Path
import argparse
from time import perf_counter_ns
from fractions import Fraction
from collections import Counter

import numpy as np
from generic_agents.smoke_sequence import _aligned
from scripts import fire_plume_context as rank
from scripts import fire_refine_assess as prior
from scripts import fire_refine_burden as controls
from scripts.fire_refine_metrics import evaluate, _located, _burden
from scripts.fire_plume_context_fit import (
    ARMS,
    TRAIN,
    positions,
    features,
    aligned,
    code,
)
from scripts.fire_scene_candidates import (
    PRIMARY,
    CONTROL,
    SELECTED,
    read,
    require,
    seal,
    _verify,
)

MODEL = "ccd2adf150301fe4c37c1ef384e1038ef74d9fba864baac448ef7cd9e1a45abc"
PEAKS = "9389069ab5303dd37fac0d00374249a2288195ae5205ba85463801f318094b0b"
METHODS = (
    "history",
    "monitor_fill",
    "photo",
    "context",
    "rise",
    "agreement",
    "preserve",
)


def choose(values, x, models):
    """Neither time since reported ignition nor truth is passed into ranking."""
    answers = {}
    options = positions(values)
    for name, spec in models.items():
        if not options:
            answers[name] = None
            continue
        scores = rank.logits(spec["model"], x)
        require(len(scores) == len(options) and np.isfinite(scores).all())
        strongest = int(scores.argmax())
        answers[name] = (
            prior.report.compact(options[strongest])
            if scores[strongest] > spec["limit"] + 1e-5
            else None
        )
    return answers


def _free(r):
    return (
        r["good"]
        and r.get("state", "ok") == "ok"
        and not (r["alarm"] or r["follow"] or r["current"])
    )


def _overlap(box, ref):
    left, top, right, bottom = map(lambda v: Fraction(str(v)), box)
    x, y, r, b = map(lambda v: Fraction(str(v)), ref)
    common = max(0, min(right, r) - max(x, left)) * max(0, min(bottom, b) - max(y, top))
    total = (right - left) * (bottom - top) + (r - x) * (b - y)
    return common / (total - common), (
        2 * x <= left + right <= 2 * r and 2 * y <= top + bottom <= 2 * b
    )


def geometry(picks, truth):
    """Post-hoc only. A nearby center never counts as a correct localization."""
    pool = positions(picks)
    scores = [[_overlap(box, ref) for ref in truth] for box in pool]
    best = [max(s)[0] for s in scores]
    selected = max(range(len(pool)), key=best.__getitem__, default=None)
    overlap = max(best, default=0)
    matches = [k for k, value in enumerate(best) if value * 2 >= 1]
    require(matches == [k for k, box in enumerate(pool) if _located(box, truth)])
    centered = any(c for options in scores for _, c in options)
    reason = (
        "missing"
        if not pool
        else "matched"
        if matches
        else "centered"
        if centered
        else "partial"
        if overlap
        else "disjoint"
    )
    return dict(
        matched=matches,
        geometry=reason,
        best=pool[selected] if overlap else None,
        iou=float(overlap),
    )


def display(r, values, x, models):
    available = bool(values)
    require(available == r["history"]["ready"])
    free = available and _free(r)
    picks = choose(values, x, models) if free else dict.fromkeys(models)
    old = r["history"]["extra"]
    joint = r["monitor_fill"]["extra"]
    # Preserve original temporal cues in all three supplement arms.
    # A ranker can only change proposed additions, never an operational cue.
    require(free or not (joint or old))
    picks["preserve"] = old or picks["context"]
    picks["agreement"] = old
    picks["rise"] = old
    if joint and not old:
        if picks["context"] and _aligned(joint, picks["context"], 0.5):
            picks["agreement"] = joint
        best = max(range(len(values)), key=lambda k: values[k]["score"])
        require(values[best]["box"] == joint)
        # The selected region must stand out against its own history and
        # the recent image-wide level. A cold view cannot supply either.
        memory = x[best * 2 + 1, rank.SPATIAL :]
        if memory[0] and (not memory[2] or memory[8] > 0) and memory[11] > 0:
            picks["rise"] = joint
    return {
        k: dict(extra=box, total=r["current"] or box, ready=available)
        for k, box in picks.items()
    }


def process(rows, predictions, models):
    begin = perf_counter_ns()
    descriptors = features(rows, predictions)
    for r, values, x in zip(rows, predictions, descriptors, strict=True):
        r.update(display(r, values, x, models))
    return round((perf_counter_ns() - begin) / 1e6, 3)


def upper_bound(rows, predictions):
    # Ground truth enters only after the displayed choices are frozen.
    examples = []
    for row, picks in zip(rows, predictions, strict=True):
        if not (row["boxes"] and 0 <= row["lag"] <= 60):
            continue
        truth = row["boxes"]
        detail = geometry(picks, truth)
        matches = detail["matched"]
        can_show = any(prior.report.compact(positions(picks)[k]) for k in matches)
        status = (
            "no_history"
            if not picks
            else "not_proposed"
            if not matches
            else "protected"
            if not _free(row) or not can_show
            else "selectable"
        )
        examples.append(
            dict(
                group=row["group"],
                event=row["event"],
                stamp=row["stamp"],
                lag=row["lag"],
                cause=status,
                **detail,
                truth=truth,
                chosen={m: row[m]["total"] for m in METHODS},
            )
        )
    report = {}
    for name, bucket in [
        ("before_60", [v for v in examples if v["lag"] < 60]),
        ("inclusive", examples),
    ]:
        report[name] = dict(
            frames=len(bucket),
            causes=dict(Counter(v["cause"] for v in bucket)),
            geometry=dict(Counter(v["geometry"] for v in bucket)),
            hits={
                m: sorted(
                    {v["event"] for v in bucket if _located(v["chosen"][m], v["truth"])}
                )
                for m in METHODS
            },
            any_events=len({v["event"] for v in bucket if v["matched"]}),
            selectable_events=len(
                {v["event"] for v in bucket if v["cause"] == "selectable"}
            ),
        )
    return dict(windows=report, cases=examples)


def workload(root, archive, output, models):
    info = read(archive / "controls", "report", CONTROL)
    streams, expected = controls.measure(
        controls.source(root), archive, "mps", info["base"], info["forecasts"][0]
    )
    require(expected == info["mps"])
    peak = read(output / "peaks", "index", PEAKS)
    require(
        peak["control"] == CONTROL
        and peak["selection"] == SELECTED
        and set(peak["parts"]) == set(streams)
    )
    bound = read(archive / "controls" / "mps", "predictions", info["forecasts"][0])
    durations = {}
    for key, stream in streams.items():
        items = []
        for i, pin in enumerate(peak["parts"][key]):
            items.extend(read(output / "peaks" / key, str(i * 96), pin))
        previous = read(archive / "controls" / "mps", key, bound["parts"][key])["rows"]
        for actual, reference in zip(items, previous, strict=True):
            _verify(actual, reference)
        durations[key] = process(stream, [row["scores"] for row in items], models)
    active = [r for part in streams.values() for r in part]
    require(len(active) == 7918)
    counts = {k: _burden(v, METHODS) for k, v in dict(streams, all=active).items()}
    return counts, durations


def _run(root, encoded, site_dir, previous, micro, archive, models, device):
    groups = prior.report.datasets(root, encoded)
    groups["additional"] = site_dir / "comparison", prior.report.extra(site_dir, groups)
    reference = read(archive, "results", PRIMARY)
    scores, config, _ = prior.ingest(micro, archive, reference[device], device, groups)
    labels = prior.report.source(root)
    aligned(groups["timeline"][1], labels["timeline"])
    records, valid = prior.score(groups, scores, config, labels, site_dir, previous)
    require(valid == reference["validation" if device == "mps" else "cpu_validation"])
    require(
        evaluate(records, prior.METHODS)
        == reference["measurements" if device == "mps" else "other"]
    )
    prior.supplemental(records)
    durations = {}
    for name, rows in records.items():
        if name == "additional":
            _, baseline = prior.external(site_dir)
        else:
            baseline = prior.report.original(
                previous / "compression", name, groups[name][1]
            )
        for r, b in zip(rows, baseline, strict=True):
            r["good"] = b["good"]
        durations[name] = process(rows, scores[name]["monitor"], models)
    return (
        evaluate(records, METHODS),
        durations,
        records,
        scores["timeline"]["monitor"],
    )


def run(root, encoded, site_dir, previous, micro, archive, output):
    card = read(output, "rank", MODEL)
    require(
        card["code"] == code("fire_plume_context", "fire_plume_context_fit")
        and card["train"] == TRAIN
        and card["selection"] == SELECTED
        and set(card["arms"]) == set(ARMS)
    )
    args = (root, encoded, site_dir, previous, micro, archive, card["arms"])
    data, elapsed, records, picks = _run(*args, "mps")
    cpu, _, repeat, _ = _run(*args, "cpu")
    changes = prior.compare(records, repeat, METHODS)
    print("scored both device paths", flush=True)
    burden, times = workload(root, archive, output, card["arms"])
    diagnostic = upper_bound(records["timeline"], picks)
    for bucket, key in (("inclusive", "inclusive"), ("before_60", "early")):
        stats = diagnostic["windows"][bucket]
        require(stats["frames"] == data[key]["annotated"])
        for name, hits in stats["hits"].items():
            require(len(hits) == data[key]["methods"][name]["events"])
    # Runtime varies between machines and must not invalidate an identical replay.
    print("postprocess_ms", {**elapsed, **times}, flush=True)
    print(
        seal(
            output / "evaluation.json",
            dict(
                development_only=True,
                acceptance=False,
                model=MODEL,
                controls=PEAKS,
                scripts=code("fire_scene_candidates", "fire_plume_context_eval"),
                initial=data,
                recomputed=cpu,
                comparison=changes,
                controls_by_group=burden,
                coverage=diagnostic,
            ),
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in (
        "root",
        "encoded",
        "site_dir",
        "previous",
        "micro",
        "archive",
        "output",
    ):
        parser.add_argument(key, type=Path)
    run(**vars(parser.parse_args()))

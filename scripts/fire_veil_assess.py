"""Test pixel cues and ranking separately on the frozen early smoke comparison."""

import argparse
from scripts import fire_veil_fit as train
from scripts.fire_veil_data import replay, read, code, seal, require, COUNTS
from scripts.fire_plume_context_review import EVALUATION
from scripts.fire_refine_metrics import _located, _burden, evaluate
from scripts.fire_plume_context import logits
from scripts.fire_onset_rank import iou
from generic_agents.fire_watch_focus import compact

PIN = "c3b29284c02e8ce585c5202b3ec0f3837057426e2e18575ab6498545ce10a019"
ARMS = tuple(train.WIDTHS)
METHODS = ("history", "photo", "context", *ARMS, *(k + "_fixed" for k in ARMS))


def choose(row, boxes, x, models):
    """The fixed arm only moves a supplemental marker. All operational cues remain intact."""
    available = bool(boxes)
    require(available == row["photo"]["ready"])
    allowed = available and replay._free(row)
    fixed = bool(row["photo"]["extra"])
    require(not fixed or allowed)
    picks = {}
    for name in ARMS:
        proposal = None
        if allowed:
            spec = models[name]
            scores = logits(spec["model"], x)
            require(len(scores) == len(boxes))
            k = int(scores.argmax())
            proposal = compact(boxes[k])
            passed = scores[k] > spec["limit"] + train.LIMIT_EPS
        else:
            passed = False
        for suffix, box in (
            ("", proposal if passed else None),
            ("_fixed", (proposal or row["photo"]["extra"]) if fixed else None),
        ):
            picks[name + suffix] = dict(
                extra=box, total=row["current"] or box, ready=available
            )
    return picks


def revise(args, name, rows, models):
    for r, (origin, boxes, x) in zip(rows, train.stream(args, name), strict=True):
        require(r["group"] == origin["group"] and r["stamp"] == origin["stamp"])
        entries = choose(r, boxes, x, models)
        require(
            all(
                bool(entries[k + "_fixed"]["extra"]) == bool(r["photo"]["extra"])
                for k in ARMS
            )
        )
        r.update(entries)


def cameras(args, models, old, reference):
    root, _, _, _, archive, previous, _ = args
    summary = read(archive / "controls", "report", replay.CONTROL)
    streams, count = replay.controls.measure(
        replay.controls.source(root),
        archive,
        "mps",
        summary["base"],
        summary["forecasts"][0],
    )
    require(count == summary["mps"])
    peaks = read(previous / "peaks", "index", replay.PEAKS)
    require(set(streams) == set(peaks["parts"]) == set(COUNTS))
    for name, rows in streams.items():
        values = []
        for i, pin in enumerate(peaks["parts"][name]):
            active = read(previous / "peaks" / name, str(i * 96), pin)
            values.extend(item["scores"] for item in active)
        replay.process(rows, values, old)
        require(_burden(rows, replay.METHODS) == reference["controls_by_group"][name])
        revise(args, name, rows, models)
        print(name, "ok", flush=True)
    combined = [r for rows in streams.values() for r in rows]
    require(len(combined) == 7918)
    return {k: _burden(v, METHODS) for k, v in dict(streams, all=combined).items()}


def audit(rows):
    changes = {}
    for name in METHODS:
        for interval, batch in (
            ("inclusive", [r for r in rows if 0 <= r["lag"] <= 60]),
            ("whole", rows),
        ):

            def located(k):
                return {
                    r["event"] for r in batch if _located(r[k]["total"], r["boxes"])
                }

            events = located(name)
            baseline = located("photo")
            changes.setdefault(name, {})[interval] = dict(
                events=sorted(events),
                gained=sorted(events - baseline),
                lost=sorted(baseline - events),
            )
    examples = []
    for row in rows:
        if row["boxes"] and 0 <= row["lag"] <= 60:
            choices = {k: row[k]["total"] for k in METHODS}
            examples.append(
                dict(
                    group=row["group"],
                    stamp=row["stamp"],
                    event=row["event"],
                    lag=row["lag"],
                    chosen=choices,
                    truth=row["boxes"],
                    overlap={
                        k: max(iou(v, box) for box in row["boxes"])
                        for k, v in choices.items()
                    },
                )
            )
    return changes, examples


def run(args, early):
    root, encoded, site_dir, micro, archive, previous, output = args
    spec = read(output, "models", PIN)
    require(
        spec["policy"] == train.data.signature()
        and spec["code"] == code("fire_veil_fit")
        and spec["development_only"] is True
        and spec["train"] == train.PINS["train"]
        and spec["valid"] == train.PINS["valid"]
    )
    reference = read(previous, "evaluation", EVALUATION)
    card = read(previous, "rank", replay.MODEL)
    require(
        reference["model"] == replay.MODEL
        and reference["scripts"]
        == code("fire_scene_candidates", "fire_plume_context_eval")
        and card["code"] == code("fire_plume_context", "fire_plume_context_fit")
    )
    data, _, records, _ = replay._run(
        root, encoded, site_dir, early, micro, archive, card["arms"], "mps"
    )
    require(data == reference["initial"])
    for name, rows in records.items():
        revise(args, name, rows, spec["models"])
    metrics = evaluate(records, METHODS)
    changes, examples = audit(records["timeline"])
    for name in METHODS:
        require(
            len(changes[name]["inclusive"]["events"])
            == metrics["inclusive"]["methods"][name]["events"]
        )
    require(len(examples) == 25)
    burden = cameras(args, spec["models"], card["arms"], reference)
    print(
        seal(
            output / "evaluation.json",
            dict(
                development_only=True,
                acceptance=False,
                reference=EVALUATION,
                models=PIN,
                code=code("fire_veil_assess"),
                metrics=metrics,
                changes=changes,
                cases=examples,
                controls=burden,
            ),
        )
    )


if __name__ == "__main__":
    from pathlib import Path

    parser = argparse.ArgumentParser(description=__doc__)
    train.data.paths(parser)
    parser.add_argument("early", type=Path)
    parameters = vars(parser.parse_args())
    early = parameters.pop("early")
    run(tuple(parameters.values()), early)

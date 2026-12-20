"""Exploratory geometry comparison after viewing the development ranking failures."""

import argparse
from pathlib import Path

import numpy as np

from generic_agents.fire_watch_focus import compact
from scripts import fire_veil_assess as study
from scripts import fire_veil_fit as fit
from scripts.fire_refine_data import code, read, require, seal
from scripts.fire_refine_metrics import _located

SOURCE = "d0f374172215bbefffc2b56c0860315a37c9cc09e78f3a374c2aa620a8854acb"
HEADS = ("color", "motion")
GEOMETRIES = ("selected", "native", "interior", "both")


def clipped(box):
    return min(box[0], box[1], 1 - box[2], 1 - box[3]) <= 0


def shared(first, second):
    """Require a strict majority of the winning region, even for a larger alternative."""
    a, b, c, d = first
    x, y, r, t = second
    overlap = max(0, min(c, r) - max(a, x)) * max(0, min(d, t) - max(b, y))
    return overlap * 2 > (c - a) * (d - b)


def alternatives(boxes, original, scores):
    """Never open a new frame or switch to a separate location elsewhere in the image."""
    require(
        len(boxes) == len(original) == len(scores) > 0 and np.isfinite(scores).all()
    )
    order = np.argsort(-np.asarray(scores), kind="stable")
    best = order[0]
    selected = compact(boxes[best])
    require(selected and scores[best] > fit.LIMIT_EPS)
    second = best
    if clipped(selected):
        second = next(
            (
                j
                for j in order
                if scores[j] > fit.LIMIT_EPS
                and compact(boxes[j])
                and not clipped(boxes[j])
                and shared(selected, boxes[j])
            ),
            best,
        )

    def native(i):
        candidate = compact(original[i])
        return (
            candidate
            if (
                candidate
                and shared(boxes[i], candidate)
                and shared(selected, candidate)
                and (i == best or not clipped(candidate))
            )
            else boxes[i]
        )

    return dict(
        selected=selected,
        native=native(best),
        interior=boxes[second],
        both=native(second),
    )


def explore(args, early):
    source = read(args[-1], "evaluation", SOURCE)
    spec = read(args[-1], "models", source["models"])
    require(
        source["code"] == code("fire_veil_assess")
        and spec["code"] == code("fire_veil_fit")
    )
    rows = list(fit.stream(args, "timeline"))
    raw = fit.data.split(*args[:-1], "timeline")[-1]
    decisions = []
    for (row, boxes, x), peaks in zip(rows, raw, strict=True):
        decisions.append(
            (
                row,
                boxes,
                [v["original"] for v in peaks for _ in (0, 1)],
                {
                    k: study.logits(spec["models"][k]["model"], x)
                    - spec["models"][k]["limit"]
                    for k in HEADS
                },
            )
        )
    # Historical records determine which images can display a supplementary cue.
    # These decisions are identical to the already recorded evaluation.
    root = args[0]
    reference = study.replay.prior.report
    base = reference.original(
        early / "compression", "timeline", [row for row, *_ in decisions]
    )
    frozen = []
    for (row, boxes, original, values), frame in zip(decisions, base, strict=True):
        require(row["watch"] == frame["sha"])
        output = {}
        for k, scores in values.items():
            available = frame["good"] and not (
                frame["alarm"] or frame["cue"] or frame["follow"]
            )
            extra = bool(
                available
                and boxes
                and max(scores) > fit.LIMIT_EPS
                and compact(boxes[int(scores.argmax())])
            )
            options = (
                alternatives(boxes, original, scores)
                if extra
                else dict.fromkeys(GEOMETRIES, frame["cue"])
            )
            output[k] = dict(extra=extra, choices=options)
        frozen.append(output)
    labels = reference.source(root)["timeline"]
    fit.data.fit.aligned([r for r, *_ in decisions], labels)
    zero = reference.earliest(labels)
    records = []
    for label, output in zip(labels, frozen, strict=True):
        if not label["box"]:
            continue
        records.append(
            dict(
                event=label["event"],
                stamp=label["stamp"],
                group=label["group"],
                lag=label["stamp"] - zero[label["event"]],
                truth=label["box"],
                outputs=output,
            )
        )
    require(len(records) == source["metrics"]["timeline"]["annotated"])
    summary = {}
    for k in HEADS:
        info = source["metrics"]["timeline"]["methods"][k]
        require(sum(r[k]["extra"] for r in frozen) == info["extra"])

        def hits(arm):
            return {
                i
                for i, r in enumerate(records)
                if _located(r["outputs"][k]["choices"][arm], [r["truth"]])
            }

        correct = hits("selected")
        require(len(correct) == info["located"])
        result = {}
        for arm in GEOMETRIES:
            good = hits(arm)
            onset = sorted(
                {records[i]["event"] for i in good if 0 <= records[i]["lag"] <= 60}
            )
            total = sorted({records[i]["event"] for i in good})
            result[arm] = dict(
                correct=len(good),
                early=onset,
                events=total,
                gained=sorted(good - correct),
                lost=sorted(correct - good),
                changed=sum(
                    v[k]["choices"][arm] != v[k]["choices"]["selected"] for v in frozen
                ),
            )
        require(
            result["selected"]["early"] == source["changes"][k]["inclusive"]["events"]
        )
        summary[k] = result
    print(
        seal(
            args[-1] / "extent.json",
            dict(
                development_only=True,
                post_hoc=True,
                acceptance=False,
                source=SOURCE,
                code=code("fire_veil_extent"),
                summary=summary,
                annotated=records,
            ),
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    fit.data.paths(parser)
    parser.add_argument("early", type=Path)
    params = vars(parser.parse_args())
    early = params.pop("early")
    explore(tuple(params.values()), early)

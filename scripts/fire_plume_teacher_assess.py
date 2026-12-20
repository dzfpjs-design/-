"""Compare the same registered exposures under frozen validation and equal-workload thresholds."""

import argparse
from pathlib import Path

import cv2
import torch

from generic_agents.fire_watch_focus import compact
from scripts import fire_plume_quality_assess as baseline
from scripts import fire_plume_teacher_replay as trial
from scripts import fire_plume_teacher_trace as audit
from scripts.fire_plume_recover import PREDICTIONS
from scripts.fire_plume_recovery_review import BASELINE
from scripts.fire_refine_data import code, read, require, seal
from scripts.fire_refine_metrics import _burden, _located, evaluate
from scripts.fire_site_report import eligible, MARGIN

METHODS = ("quality", *trial.teacher.ARMS)


def budget(scores, n):
    """Descriptive comparison only. Never split a tie by event order or copy this limit to deployment."""
    values = sorted(scores, reverse=True)
    require(
        0 < n < len(values)
        and 0 <= values[-1] <= values[0] <= 1
        and values[n - 1] > values[n]
    )
    cutoff = (values[n - 1] + values[n]) / 2 - MARGIN
    require(0 <= cutoff < 1 and sum(eligible(s, cutoff) for s in values) == n)
    return cutoff


def minimum_reviews(scores, point, allowed, ready):
    """Lower bound on control frames if changing only the cutoff to include this correct top choice."""
    if not allowed or not ready or point["peak"] != 1 or point["score"] <= MARGIN:
        return None
    return sum(score >= point["score"] for score in scores)


def pick(row, entry):
    box = entry["predictions"]["quality"][0]
    if entry["state"] == "ok" and baseline.permitted(row) and compact(box["box"]):
        return box


def attach(row, method, entry, limit):
    extra = pick(row, entry)
    mark = extra["box"] if extra and eligible(extra["score"], limit) else None
    row[method] = dict(
        ready=entry["state"] == "ok", extra=mark, total=row["current"] or mark
    )


def streams(args, early):
    root, encoded, site, micro, archive, previous, _ = args
    rep = baseline.replay
    ref = read(previous, "evaluation", baseline.EVALUATION)
    arms = read(previous, "rank", rep.MODEL)["arms"]
    score, _, records, _ = rep._run(
        root, encoded, site, early, micro, archive, arms, "mps"
    )
    require(score == ref["initial"])
    report = read(archive / "controls", "report", rep.CONTROL)
    controls, counts = rep.controls.measure(
        rep.controls.source(root),
        archive,
        "mps",
        report["base"],
        report["forecasts"][0],
    )
    require(counts == report["mps"] and set(controls) == set(baseline.COUNTS))
    parts = read(previous / "peaks", "index", rep.PEAKS)
    for name, rows in controls.items():
        values = []
        for k, pin in enumerate(parts["parts"][name]):
            values.extend(
                r["scores"] for r in read(previous / "peaks" / name, str(k * 96), pin)
            )
        rep.process(rows, values, arms)
        require(_burden(rows, rep.METHODS) == ref["controls_by_group"][name])
    return records, controls


def compare(args, early, output, models, replayed):
    source = args[-1]
    ref = read(source, "evaluation", BASELINE)
    old = read(source / "replay", "index", PREDICTIONS)
    require(
        read(source / "replay", "protocol", old["policy"])
        == trial.replay.policy(baseline.MODEL)
    )
    frozen = trial.verify(output, models, replayed)
    frozen["quality"] = old
    original = trial.teacher.base.restore(source, baseline.MODEL)
    weights = {
        name: trial.teacher.restore(output, models, name) for name in trial.teacher.ARMS
    }
    weights["quality"] = original
    limits = {name: v[1]["quality"]["temporal"]["limit"] for name, v in weights.items()}
    records, controls = streams(args, early)
    cases = {}
    pending = {name: [] for name in METHODS}
    for name, rows in {**controls, **records}.items():
        samples = []
        for method in METHODS:
            trial_args = (
                *args[:-1],
                source if method == "quality" else output / method,
            )
            samples.append(trial.replay.predictions(trial_args, name, frozen[method]))
        for i, (r, *group) in enumerate(zip(rows, *samples, strict=True)):
            src, entry = group[0]
            require((r["group"], r["stamp"]) == (src["group"], src["stamp"]))
            require(all(s == src and p["state"] == entry["state"] for s, p in group))
            for method, (_, p) in zip(METHODS, group, strict=True):
                attach(r, method, p, limits[method])
                if name in controls and (chosen := pick(r, p)):
                    pending[method].append(chosen["score"])
                if method == "quality":
                    require(r[method] == baseline.choices(r, p, original[1])["quality"])
                if name == "timeline" and r["boxes"] and 0 <= r["lag"] <= 60:
                    cases.setdefault(i, {})[method] = p["predictions"]["quality"]
                # Only retain the top prediction for the matched-workload analysis.
                r["paired_" + method] = dict(
                    state=p["state"],
                    predictions={"quality": p["predictions"]["quality"][:1]},
                )
        print("joined", name, len(rows), flush=True)
    metrics = evaluate(records, list(METHODS))
    for stage in ("timeline", "early", "inclusive", "before", "days", "additional"):
        require(
            metrics[stage]["methods"]["quality"]
            == ref["metrics"][stage]["methods"]["quality"]
        )
    amounts = {name: _burden(rows, METHODS) for name, rows in controls.items()}
    target = sum(group["methods"]["quality"]["added"] for group in amounts.values())
    require(target == 255 and len(cases) == 25)
    matched = {method: budget(pending[method], target) for method in METHODS}
    for rows in [*records.values(), *controls.values()]:
        for r in rows:
            for method in METHODS:
                entry = r.pop("paired_" + method)
                attach(r, "equal_" + method, entry, matched[method])
    equal = ["equal_" + method for method in METHODS]
    equal_work = {name: _burden(rows, equal) for name, rows in controls.items()}
    require(
        all(
            sum(group["methods"][k]["added"] for group in equal_work.values()) == target
            for k in equal
        )
    )
    evidence = []
    for i, label, tensors in audit.maps(
        args, {key: net.to("mps") for key, (net, _) in weights.items()}
    ):
        row = records["timeline"][i]
        require(i in cases and row["boxes"] == [label["box"]])
        details = {}
        for method, frame in tensors.items():
            point = audit.trace(frame, label["box"], cases[i][method])
            point.update(
                shown=_located(row[method]["extra"], row["boxes"]),
                matched=_located(row["equal_" + method]["extra"], row["boxes"]),
            )
            point["minimum_reviews"] = minimum_reviews(
                pending[method], point, baseline.permitted(row), row["quality"]["ready"]
            )
            details[method] = point
        x, y, r, b = label["box"]
        w, h = label["size"]
        evidence.append(
            dict(
                id=i,
                event=row["event"],
                lag=row["lag"],
                allowed=bool(baseline.permitted(row)),
                ready=row["quality"]["ready"],
                original_size=[(r - x) * w, (b - y) * h],
                input_size=[(r - x) * 960, (b - y) * 640],
                methods=details,
            )
        )
    require(set(cases) == {item["id"] for item in evidence})
    report = dict(
        acceptance=False,
        field_evidence=False,
        models=models,
        replay=replayed,
        baseline=BASELINE,
        code=code(
            "fire_plume_teacher_assess",
            "fire_plume_teacher_trace",
            "fire_refine_metrics",
            "fire_plume_quality_assess",
        ),
        cutoffs=limits,
        metrics=metrics,
        controls=amounts,
        budget=target,
        comparison_cutoffs=matched,
        matched=evaluate(records, equal),
        matched_work=equal_work,
        cases=evidence,
        stages={m: audit.funnel(evidence, m) for m in METHODS},
    )
    return seal(output / "evaluation.json", report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    trial.replay.data.paths(parser)
    parser.add_argument("early", type=Path)
    parser.add_argument("result", type=Path)
    parser.add_argument("models")
    parser.add_argument("replayed")
    *paths, early, out, models, replayed = vars(parser.parse_args()).values()
    torch.set_num_threads(4)
    cv2.setNumThreads(1)
    print("evaluation", compare(paths, early, out, models, replayed))

"""Score frozen whole-image results against crop-only training. No model selection here."""

import argparse
from collections import Counter
from pathlib import Path
import cv2
import torch

from scripts import fire_plume_full_replay as trial
from scripts import fire_plume_teacher_assess as old
from scripts.fire_plume_teacher_view import EVALUATION
from scripts.fire_refine_data import code, read, require, seal
from scripts.fire_refine_metrics import _burden, _located, evaluate
from generic_agents.fire_watch_focus import compact

METHODS = ("continued", trial.model.ARM)


def diagnose(box, truth):
    """Hold one of center and size fixed; neither counterfactual is a prediction."""

    def measure(values):
        left, t, r, b = values
        require(0 <= left < r <= 1 and 0 <= t < b <= 1)
        return ((left + r) / 2, (t + b) / 2), (r - left, b - t)

    def rect(center, size):
        x, y = center
        w, h = size
        return [x - w / 2, y - h / 2, x + w / 2, y + h / 2]

    if not compact(box):
        return "invalid"
    if _located(box, [truth]):
        return "located"
    center, extent = measure(box)
    actual, span = measure(truth)
    # Keep rectangles untrimmed in this diagnostic so shifting never changes area.
    moved = _located(rect(actual, extent), [truth])
    resized = _located(rect(center, span), [truth])
    if moved and resized:
        return "either"
    return "center" if moved else "size" if resized else "both"


def joined(args, source, result, model_pin, index_pin):
    ref = read(source, "evaluation", EVALUATION)
    current = trial.verify(result, model_pin, index_pin)
    previous = old.trial.verify(source, ref["models"], ref["replay"])["continued"]
    first = old.trial.teacher.restore(source, ref["models"], "continued")
    second = trial.model.restore(result, model_pin)
    card = read(result / trial.model.ARM, "selected", model_pin)
    plan = read(result, "inputs", card["plan"])
    schedule = read(
        source, "schedule", read(source, "models", ref["models"])["schedule"]
    )
    require(schedule["samples"] == plan["samples"])
    configs = dict(zip(METHODS, [first, second], strict=True))
    limits = {k: v[1]["quality"]["temporal"]["limit"] for k, v in configs.items()}
    require(limits["continued"] == ref["cutoffs"]["continued"])

    def stream(name):
        a = trial.replay.predictions((*args, source / "continued"), name, previous)
        b = trial.replay.predictions((*args, result), name, current)
        for (left, m), (right, n) in zip(a, b, strict=True):
            require(left == right and m["state"] == n["state"])
            yield left, dict(zip(METHODS, [m, n], strict=True))

    return ref, stream, {k: v[0] for k, v in configs.items()}, limits


def check_positions(args, networks, marked, timeline, scores):
    results = []
    for i, label, tensors in old.audit.maps(
        args, {k: v.to("mps") for k, v in networks.items()}
    ):
        row = timeline[i]
        require(row["boxes"] == [label["box"]])
        methods = {}
        for method, image in tensors.items():
            truth = label["box"]
            expected = marked[i][method]
            p = old.audit.trace(image, truth, expected)
            ready = row[method]["ready"]
            allowed = bool(old.baseline.permitted(row))
            p.update(
                shown=_located(row[method]["extra"], [truth]),
                matched=_located(row["equal_" + method]["extra"], [truth]),
                minimum_reviews=old.minimum_reviews(scores[method], p, allowed, ready),
                diagnosis=diagnose(expected[0]["box"], truth),
            )
            methods[method] = p
        results.append(
            dict(
                id=i,
                event=row["event"],
                lag=row["lag"],
                allowed=allowed,
                ready=ready,
                alarm=bool(row["alarm"]),
                methods=methods,
            )
        )
    require(set(marked) == {r["id"] for r in results} and len(results) == 25)
    return results


def run(args, early, source, result, model_pin, index_pin):
    ref, stream, networks, limits = joined(
        args[:-1], source, result, model_pin, index_pin
    )
    records, controls = old.streams(args, early)
    sets = {**controls, **records}
    require(set(sets) == set(trial.replay.GROUPS))
    marked = {}
    pending = {m: [] for m in METHODS}
    for name, rows in sets.items():
        for i, (row, (origin, pair)) in enumerate(zip(rows, stream(name), strict=True)):
            require((origin["group"], origin["stamp"]) == (row["group"], row["stamp"]))
            for m, pred in pair.items():
                old.attach(row, m, pred, limits[m])
                if name in controls and (point := old.pick(row, pred)):
                    pending[m].append(point["score"])
                if name == "timeline" and row["boxes"] and 0 <= row["lag"] <= 60:
                    marked.setdefault(i, {})[m] = pred["predictions"]["quality"]
                row["saved_" + m] = pred
        print(name, len(rows), flush=True)
    target = ref["budget"]
    same = {m: old.budget(pending[m], target) for m in METHODS}
    for rows in sets.values():
        for row in rows:
            for m in METHODS:
                old.attach(row, "equal_" + m, row.pop("saved_" + m), same[m])
    equal = ["equal_" + m for m in METHODS]
    metrics = evaluate(records, list(METHODS))
    matched = evaluate(records, equal)
    amounts = {k: _burden(rows, METHODS) for k, rows in controls.items()}
    work = {k: _burden(rows, equal) for k, rows in controls.items()}
    for m in equal:
        require(sum(group["methods"][m]["added"] for group in work.values()) == target)
    for section, baseline, values in (
        ("metrics", "continued", metrics),
        ("matched", "equal_continued", matched),
    ):
        for k in (
            "timeline",
            "before",
            "days",
            "early",
            "edge",
            "inclusive",
            "additional",
        ):
            require(
                values[k]["methods"][baseline] == ref[section][k]["methods"][baseline]
            )
    cases = check_positions(args, networks, marked, records["timeline"], pending)
    stages = {m: old.audit.funnel(cases, m) for m in METHODS}
    require(stages["continued"] == ref["stages"]["continued"])
    reasons = {
        m: dict(
            Counter(
                item["methods"][m]["diagnosis"]
                for item in cases
                if item["allowed"] and item["ready"]
            )
        )
        for m in METHODS
    }
    return seal(
        result / "evaluation.json",
        dict(
            acceptance=False,
            field_evidence=False,
            prior=EVALUATION,
            model=model_pin,
            replay=index_pin,
            code=code(
                "fire_plume_full_assess",
                "fire_refine_metrics",
                "fire_plume_teacher_assess",
                "fire_plume_teacher_trace",
            ),
            groups={name: len(rows) for name, rows in sets.items()},
            metrics=metrics,
            matched=matched,
            budget=target,
            cutoffs=limits,
            equal_cutoffs=same,
            controls=amounts,
            matched_work=work,
            cases=cases,
            stages=stages,
            diagnoses=reasons,
        ),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    trial.replay.data.paths(parser)
    for key in ("early", "source", "result"):
        parser.add_argument(key, type=Path)
    parser.add_argument("model")
    parser.add_argument("index")
    *inputs, early, source, result, model_pin, index_pin = vars(
        parser.parse_args()
    ).values()
    torch.set_num_threads(3)
    cv2.setNumThreads(1)
    print(
        "report", run(inputs, early, source, result, model_pin, index_pin), flush=True
    )

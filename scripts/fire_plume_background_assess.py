"""Measure fixed-camera history against matched training, including missed and oversized boxes."""

import argparse
from collections import Counter
from pathlib import Path

import cv2
import numpy as np
import torch
from scripts import fire_plume_background_replay as replay
from scripts import fire_plume_teacher_assess as old
from scripts.fire_plume_teacher_view import EVALUATION
from scripts.fire_refine_data import code, read, require, seal
from scripts.fire_refine_metrics import _burden, _located, evaluate

METHODS = ("continued", "background")
prior = replay.prior


def coverage(mark, truth):
    """How much of the reference lies inside this mark? Never substitutes for the IoU criterion."""
    if not mark:
        return 0.0
    left, top, right, bottom = truth
    w = max(0, min(right, mark[2]) - max(left, mark[0]))
    h = max(0, min(bottom, mark[3]) - max(top, mark[1]))
    return w * h / ((right - left) * (bottom - top))


def paired(args, output, models, model_pin, index_pin):
    previous = read(models, "evaluation", EVALUATION)
    old_index = old.trial.verify(models, previous["models"], previous["replay"])[
        "continued"
    ]
    original = old.trial.teacher.restore(models, previous["models"], "continued")
    directory = output / "replay"
    current_index = read(directory, "index", index_pin)
    require(set(current_index["parts"]) == set(prior.GROUPS))
    require(
        read(directory, "protocol", current_index["policy"]) == replay.policy(model_pin)
    )
    fresh = replay.model.restore(output, model_pin)
    card = read(output / replay.model.ARM, "selected", model_pin)
    plan = read(output, "inputs", card["plan"])
    prior_plan = read(
        models, "schedule", read(models, "models", previous["models"])["schedule"]
    )
    require(prior_plan["samples"] == plan["samples"])
    networks = dict(zip(METHODS, (original[0], fresh[0]), strict=True))
    limits = dict(
        zip(
            METHODS,
            (
                original[1]["quality"]["temporal"]["limit"],
                fresh[1]["quality"]["temporal"]["limit"],
            ),
            strict=True,
        )
    )
    require(limits["continued"] == previous["cutoffs"]["continued"])

    def frames(name):
        old_values = prior.predictions((*args, models / "continued"), name, old_index)
        new_values = prior.predictions((*args, output), name, current_index)
        for (a, x), (b, y) in zip(old_values, new_values, strict=True):
            require(
                a == b and x["state"] == y["state"] and y["mode"] in replay.model.MODES
            )
            require((y["mode"] in replay.model.MODES[:3]) == (y["state"] == "ok"))
            yield a, dict(continued=x, background=y)

    return previous, networks, limits, frames


@torch.inference_mode()
def inspect(args, net, marked, rows, pending):
    cam = replay.model.background.Camera(args, "timeline")
    labels = replay.model.teacher.source(args[0])["timeline"]
    prior.data.fit.aligned(cam.rows, labels)
    net.to("mps")
    findings = []
    for start in sorted({i // 8 * 8 for i in marked}):
        ids = range(start, min(start + 8, len(rows)))
        samples = [cam.frame(i) for i in ids]
        images = torch.from_numpy(np.stack([a for a, _ in samples])).to("mps")
        flags = torch.tensor([bool(cam.refs[i]) for i in ids], device="mps")
        raw = net(prior.detector.encode(images, flags)).cpu().numpy()
        for i in ids:
            if i not in marked:
                continue
            label = labels[i]
            r = rows[i]
            entry = marked[i]
            require(
                r["boxes"] == [label["box"]] and samples[i - start][1] == entry["mode"]
            )
            p = old.audit.trace(
                raw[i - start], label["box"], entry["predictions"]["quality"]
            )
            allowed = bool(old.baseline.permitted(r))
            usable = entry["state"] == "ok"
            p.update(
                shown=_located(r["background"]["extra"], r["boxes"]),
                minimum_reviews=old.minimum_reviews(pending, p, allowed, usable),
            )
            findings.append(
                dict(
                    id=i,
                    event=r["event"],
                    lag=r["lag"],
                    mode=entry["mode"],
                    ready=usable,
                    allowed=allowed,
                    methods=dict(background=p),
                    alarm=bool(r["alarm"]),
                    original_match=_located(r["current"], r["boxes"]),
                    original_coverage=coverage(r["current"], label["box"]),
                    reference_ages=[
                        r["stamp"] - cam.rows[j]["stamp"] for j in entry["history"]
                    ],
                )
            )
    return findings


def run(inputs, early, models, output, model_pin, index_pin):
    previous, networks, limits, frames = paired(
        inputs[:-1], output, models, model_pin, index_pin
    )
    records, controls = old.streams(inputs, early)
    marked = {}
    pending = {m: [] for m in METHODS}
    counts = {}
    for name, rows in {**controls, **records}.items():
        usage = Counter()
        for i, (r, (src, predictions)) in enumerate(
            zip(rows, frames(name), strict=True)
        ):
            require((src["group"], src["stamp"]) == (r["group"], r["stamp"]))
            fresh = predictions["background"]
            usage[fresh["mode"]] += 1
            for m, p in predictions.items():
                old.attach(r, m, p, limits[m])
                if name in controls and (point := old.pick(r, p)):
                    pending[m].append(point["score"])
                r["saved_" + m] = p
            if name == "timeline" and r["boxes"] and 0 <= r["lag"] <= 60:
                marked[i] = fresh
        counts[name] = dict(usage)
        print(name, len(rows), dict(usage), flush=True)
    result = evaluate(records, list(METHODS))
    work = {k: _burden(v, METHODS) for k, v in controls.items()}
    n = previous["budget"]
    equal = {m: old.budget(pending[m], n) for m in METHODS}
    for rows in [*controls.values(), *records.values()]:
        for r in rows:
            for m in METHODS:
                old.attach(r, "equal_" + m, r.pop("saved_" + m), equal[m])
    eq = ["equal_" + m for m in METHODS]
    compared = evaluate(records, eq)
    matched = {k: _burden(v, eq) for k, v in controls.items()}
    for key in (
        "timeline",
        "before",
        "days",
        "early",
        "edge",
        "inclusive",
        "additional",
    ):
        require(
            result[key]["methods"]["continued"]
            == previous["metrics"][key]["methods"]["continued"]
        )
        require(
            compared[key]["methods"]["equal_continued"]
            == previous["matched"][key]["methods"]["equal_continued"]
        )
    for name, group in work.items():
        require(
            group["methods"]["continued"]
            == previous["controls"][name]["methods"]["continued"]
        )
    require(
        all(
            sum(group["methods"][m]["added"] for group in matched.values()) == n
            for m in eq
        )
    )
    require(set(marked) == {x["id"] for x in previous["cases"]})
    cases = inspect(
        inputs[:-1],
        networks["background"],
        marked,
        records["timeline"],
        pending["background"],
    )
    return seal(
        output / "evaluation.json",
        dict(
            acceptance=False,
            field_evidence=False,
            prior=EVALUATION,
            model=model_pin,
            replay=index_pin,
            code=code(
                "fire_plume_background_assess",
                "fire_plume_teacher_assess",
                "fire_plume_teacher_trace",
                "fire_refine_metrics",
                "fire_plume_quality_assess",
            ),
            cutoffs=limits,
            budget=n,
            equal_cutoffs=equal,
            metrics=result,
            controls=work,
            matched=compared,
            matched_work=matched,
            modes=counts,
            cases=cases,
            stages=old.audit.funnel(cases, "background"),
        ),
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    prior.data.paths(p)
    for k in ("early", "models", "dest"):
        p.add_argument(k, type=Path)
    p.add_argument("model_pin")
    p.add_argument("index_pin")
    *args, early, models, out, m, i = vars(p.parse_args()).values()
    cv2.setNumThreads(1)
    torch.set_num_threads(4)
    print("evaluation", run(args, early, models, out, m, i))

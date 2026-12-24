"""Check one extra same-location hint using independent exposure history, never a future frame."""

import argparse
from pathlib import Path

import cv2
import numpy as np
import torch

from scripts import fire_plume_transmission_score as study
from scripts.fire_plume_context import _iou
from scripts.fire_refine_data import read, require, seal, code
from scripts.fire_refine_metrics import evaluate

ASSESSMENT = "8130d9478a7508462892c85facc6aeb2bea80b0ebdb1073cc6e71bf9bfe04727"
VARIANTS = ("high", "rgb", "native")
METHODS = ("baseline", *VARIANTS)


def agrees(a, b, lower):
    return bool(a and b and _iou(np.asarray(a), np.asarray(b)) >= lower)


def match(now, prev, arm, cutoff):
    """Both encodings see the same place twice. Only the current auxiliary score can qualify."""
    require(arm in VARIANTS)
    if prev is None:
        return None
    a, b = prev["identity"], now["identity"]
    if (a["group"] != b["group"] or a["size"] != b["size"]
            or a["source_size"] != b["source_size"]
            or a["digest"] == b["digest"] or a["watch"] == b["watch"]
            or not 48 <= b["stamp"] - a["stamp"] <= 72
            or not b["previous"] or b["previous"][0] != prev["id"]):
        return None
    def place(frame, method):
        p = frame["points"][method]
        return study.compact(p["box"]) if p else None
    candidate = now["points"][arm]
    if not candidate or not study.eligible(candidate["score"], cutoff):
        return None
    x, y = place(prev, "watch"), place(prev, arm)
    z, w = place(now, "watch"), place(now, arm)
    if agrees(x, y, .50) and agrees(z, w, .50) and agrees(x, z, .30) and agrees(y, w, .30):
        return w


def attach(rows, identities, predictions, limits):
    last, extra = {}, []
    for i, (r, src, prediction) in enumerate(zip(rows, identities, predictions, strict=True)):
        require(prediction["id"] == i and (r["group"], r["stamp"]) == (src["group"], src["stamp"]))
        before = last.get(r["group"])
        require(not before or before["identity"]["stamp"] < r["stamp"])
        now = last[r["group"]] = dict(identity=src, **prediction)
        base = study.old.decision(r, now["points"]["watch"], limits["watch"]["limit"])
        r["baseline"] = base
        for m in VARIANTS:
            r[m] = base
            if base["extra"] or not study.old.previous.permitted(r):
                continue
            box = match(now, before, m, limits[m]["limit"])
            if box is not None:
                r[m] = dict(total=box, extra=box, ready=True)
                extra.append(dict(id=i, arm=m, box=box, gap=r["stamp"]-before["identity"]["stamp"]))
    return extra


def run(args, early, output):
    study_record = read(output, "assessment", ASSESSMENT)
    groups = study.bound(args[:-1], output, study_record["index"])
    records, _ = study.prior.old.streams(args, early)
    extra = {}
    for name in ("timeline", "days"):
        source, predictions = groups[name]
        extra[name] = attach(records[name], source.identity, predictions, study_record["limits"])
    metrics = evaluate(dict(records, additional=[]), list(METHODS))
    del metrics["additional"]
    for section, info in metrics.items():
        if isinstance(info, dict) and "methods" in info:
            require(info["methods"]["baseline"] == study_record["metrics"][section]["methods"]["watch"])
    frames = []
    labels = study.trial.raw.source(args[0])["timeline"]
    for i, (r, label) in enumerate(zip(records["timeline"], labels, strict=True)):
        require((r["group"], r["stamp"]) == (label["group"], label["stamp"]))
        prompts = {m: dict(on=bool(r["alarm"] or r["follow"] or r[m]["total"]), box=r[m]["total"])
                   for m in METHODS}
        frames.append(dict(id=i, event=r["event"], group=r["group"], boxes=r["boxes"], lag=r["lag"],
                           t=label["t"], prompts=prompts))
    events = study.prior.summaries(frames, METHODS, False)
    require(events["baseline"] == study_record["events"]["watch"])
    return seal(output / "agreement.json", dict(
        assessment=ASSESSMENT, acceptance=False, field_evidence=False,
        code=code("fire_plume_transmission_pair", "fire_plume_context", "fire_refine_metrics",
                  "fire_plume_faint_score"), extras=extra, events=events,
        views=study.prior.summaries(frames, METHODS, True), metrics=metrics,
    ))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    study.trial.raw.data.paths(parser)
    parser.add_argument("early", type=Path)
    parser.add_argument("output_dir", type=Path)
    *inputs, early, output = vars(parser.parse_args()).values()
    cv2.setNumThreads(1)
    torch.set_num_threads(3)
    print("agreement", run(inputs, early, output))

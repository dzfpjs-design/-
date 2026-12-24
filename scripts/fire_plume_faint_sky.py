"""Test independent feature and original-image cues against camera skylines, offline only."""

import argparse
from pathlib import Path

import cv2
import numpy as np

from scripts import fire_plume_faint_score as scoring, fire_skyline_replay as sky
from scripts.fire_refine_data import code, read, require, seal
from scripts.fire_refine_metrics import _burden, evaluate

EVALUATION = "f28705dfeb228c625369060772985f5106b050c32a65ab5563e1aa6a960f0457"
COMBINED = ("either", "foot", "center")
LOCAL = ("faint", "faint_foot", "faint_center")
METHODS = ("photo", *COMBINED, *LOCAL)


def choices(base, original, faint, offset):
    """Retain operational cues including nonlocal followups. Screen only faint additions."""
    if not scoring.old.baseline.permitted(base):
        return dict.fromkeys(METHODS)
    foot = center = None
    if faint is not None and offset is not None:
        require(np.isfinite(offset))
        if offset >= 0:
            foot = faint
        if offset >= (faint[3] - faint[1]) / 2:
            center = faint
    return dict(
        photo=original, either=original or faint, foot=original or foot, center=original or center,
        faint=faint, faint_foot=foot, faint_center=center,
    )


def protocol():
    import ncnn
    return dict(
        prior=scoring.DUAL, evaluation=EVALUATION, weights=sky.FILES, revision=sky.REVISION,
        scripts=code("fire_plume_faint_sky", "fire_plume_faint_score", "fire_skyline_replay"),
        versions=[ncnn.__version__, cv2.__version__, np.__version__],
        methods=list(METHODS), field_evidence=False, acceptance=False,
    )


def join(key, src, row, earlier):
    require((src["group"], src["stamp"]) == (row["group"], row["stamp"]))
    if key not in ("timeline", "days"):
        return None
    item = earlier.pop(src["digest"])
    require(src["stamp"] == item["at"])
    if key == "timeline":
        require(item["source"] == "window" and item["group"] == src["group"])
    else:
        require(item["source"] == "day" and src["group"] == "bh-west"
                and item["group"] in ("20261203_bh-w-mobo-c", "20261204_bh-w-mobo-c"))
    value = item["results"]["original"]
    return value["region"] if value else None


def curve(folder, policy, digest, file):
    cache = folder / "sky" / digest
    marker = cache / "complete"
    if not marker.exists():
        image, levels = sky.run((digest, file))
        require(image == digest)
        pin = seal(cache / "curve.json", dict(protocol=policy, digest=digest, levels=levels))
        scoring.trial.replay.data.notify(marker, pin)
    data = read(cache, "curve", marker.read_text())
    require(data["protocol"] == policy and data["digest"] == digest)
    require(len(data["levels"]) == 384 and all(
        v is None or (type(v) is int and 10 <= v <= 374) for v in data["levels"]
    ))
    return data["levels"]


def compare(inputs, early, previous, output, weights):
    for file, pin in sky.FILES.items():
        sky.read(weights / file, pin)
    sky.setup(weights)
    policy = seal(output / "sky.json", protocol())
    base = read(output, "evaluation", EVALUATION)
    results = scoring.trial.verify(output, base["models"], base["replay"])["attenuated"]
    threshold = base["cutoffs"]["attenuated"]
    archive = read(previous, "selected", scoring.DUAL)
    earlier = {r["key"]: r for r in archive["decisions"] if r["source"] in ("window", "day")}
    require(len(earlier) == 3985)
    records, controls = scoring.old.streams(inputs, early)
    timeline = []
    traces = {}
    for name, rows in {**records, **controls}.items():
        if name == "additional":
            continue
        active = METHODS if name in ("days", "timeline") else LOCAL
        folder, suffix, *_ = scoring.trial.replay.data.split(*inputs[:-1], name)
        guesses = scoring.trial.replay.predictions((*inputs[:-1], output / "attenuated"), name, results)
        traces[name] = []
        for n, (row, (src, pred)) in enumerate(zip(rows, guesses, strict=True)):
            photo = join(name, src, row, earlier)
            scoring.old.attach(row, "attenuated", pred, threshold)
            faint = row["attenuated"]["extra"]
            offset = None
            if faint:
                image = folder / (src["digest"] + suffix)
                levels = curve(output, policy, src["watch"], image)
                offset = sky.nearby(faint, levels)
                traces[name].append(dict(id=n, watch=src["watch"], offset=offset, box=faint))
            additions = choices(row, photo, faint, offset)
            for m in active:
                row[m] = dict(ready=pred["state"] == "ok", extra=additions[m],
                              total=row["current"] or additions[m])
            if name == "timeline":
                old = base["first"]["frames"][n]
                require(old["id"] == n and old["digest"] == src["digest"])
                require(old["prompts"]["attenuated"]["box"] == row["faint"]["total"])
                require(old["prompts"]["original"]["box"] == photo)
                prompts = {}
                for m in active:
                    box = row[m]["total"]
                    prompts[m] = dict(on=bool(box or row["alarm"] or row["follow"]), box=box)
                timeline.append(dict(old, prompts=prompts))
        print(name, len(rows), len(traces[name]), flush=True)
    require(not earlier and len(timeline) == 1105)
    metrics = evaluate(dict(records, additional=[]), list(METHODS))
    del metrics["additional"]
    work = {k: _burden(rows, LOCAL) for k, rows in controls.items()}
    for name in ("before", "timeline", "days", "inclusive"):
        require(metrics[name]["methods"]["faint"] == base["metrics"][name]["methods"]["attenuated"])
    for k, entry in work.items():
        require(entry["methods"]["faint"] == base["controls"][k]["methods"]["attenuated"])
    return seal(output / "sky-summary.json", dict(
        policy=policy, acceptance=False, field_evidence=False,
        metrics=metrics, controls=work, traces=traces, frames=timeline,
        event=scoring.summaries(timeline, METHODS, False),
        view=scoring.summaries(timeline, METHODS, True),
    ))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    scoring.trial.replay.data.paths(parser)
    for key in ("early", "previous_run", "result", "weights"):
        parser.add_argument(key, type=Path)
    *inputs, early, previous, output, weights = vars(parser.parse_args()).values()
    print("result", compare(inputs, early, previous, output, weights), flush=True)

"""Verify frozen accelerator choices against CPU on the identical inputs."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path

import cv2
import torch

from scripts.fire_site_replay import (
    ARMS,
    candidates,
    checked,
    datasets,
    extra,
    load,
    predict,
    require,
    seal,
)
from scripts.fire_site_report import MARGIN, eligible


def compare(samples, reference, threshold):
    raw, guarded = [], []
    score_error = box_error = 0.0
    count = 0
    for i, (a, b) in enumerate(zip(samples, reference, strict=True)):
        require(a["state"] == b["state"])
        if a["state"] != "ok":
            continue
        count += 1
        diff = abs(a["score"] - b["score"])
        spatial = max(abs(x - y) for x, y in zip(a["box"], b["box"], strict=True))
        score_error, box_error = max(score_error, diff), max(box_error, spatial)
        if (a["score"] > threshold) != (b["score"] > threshold):
            raw.append(dict(index=i, cpu=a["score"], original=b["score"], cutoff=threshold))
        if eligible(a["score"], threshold) != eligible(b["score"], threshold):
            guarded.append(i)
    return dict(count=count, raw=raw, guarded=guarded, score=score_error, box=box_error)


def check(root, encoded, dest, pin):
    torch.set_num_threads(5)
    cv2.setNumThreads(1)
    folder = dest / "forecast"
    where = dest / "cpu"
    freeze = json.loads(checked(folder / "index.json", pin))
    selection = json.loads(checked(dest / "training/selected.json", freeze["selection"]))
    training = json.loads(checked(dest / "training/protocol.json", selection["protocol"]))
    models = candidates(dest / "training", freeze["selection"], training["device"])
    for net, _ in models.values():
        net.to("cpu")
    sets = datasets(root, encoded)
    sets["additional"] = dest / "comparison", extra(dest, sets)
    outputs = {}
    metrics = {}
    for name, digest in freeze["results"].items():
        reference = json.loads(checked(folder / (name + ".json"), digest))
        rows = sets[name][1]
        images = load(dest / "cache" / name, rows, freeze["inputs"][name])
        paired = []
        for row, old in zip(rows, reference, strict=True):
            require(row["watch"] == old["watch"] and row["digest"] == old["digest"])
            paired.append(dict(digest=row["digest"], watch=row["watch"]))

        def run(arm):
            net, choice = models[arm]
            file = where / name / (arm + ".json")
            if file.is_file():
                data = json.loads(file.read_bytes())
                require(data["forecast"] == pin and data["arm"] == arm and data["partition"] == name)
                scores = data["scores"]
            else:
                scores = predict(net, images, arm, "cpu")
                seal(file, dict(forecast=pin, arm=arm, partition=name, scores=scores))
            measured = compare(scores, [s[arm] for s in reference], choice["limit"])
            return arm, scores, measured

        result = {}
        with ThreadPoolExecutor(3) as pool:
            for arm, scores, measured in pool.map(run, ARMS):
                for item, score in zip(paired, scores, strict=True):
                    item[arm] = score
                result[arm] = measured
                print(
                    name,
                    arm,
                    measured["count"],
                    len(measured["raw"]),
                    len(measured["guarded"]),
                    "error",
                    round(measured["score"], 7),
                    round(measured["box"], 6),
                    flush=True,
                )
        metrics[name] = result
        outputs[name] = seal(where / (name + ".json"), paired)
        images.clear()
    return seal(where / "report.json", dict(forecast=pin, outputs=outputs, metrics=metrics, margin=MARGIN))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for arg in ("root", "encoded", "dest"):
        parser.add_argument(arg, type=Path)
    parser.add_argument("--forecast", required=True)
    args = parser.parse_args()
    print(check(args.root.resolve(), args.encoded, args.dest, args.forecast))

"""Restore and freeze single-exposure decisions on opened development images."""

from hashlib import sha256
import json
import os
from pathlib import Path
import sys

import torch

from scripts import fire_patch_train as train
from scripts.fire_archive_clips import read
from scripts.fire_blind_infer import check, digest, freeze

CHOSEN = "ce6449773ccc5c8a70dab2ae7d7ad517e15a8e07466e7924fd2644c367f3d7c5"


def restore(target, mode, device):
    folder = target / "专项训练"
    selection = json.loads(read(folder / "chosen.json", CHOSEN))
    check(not selection["deploy"] and not selection["acceptance"] and not selection["field_evidence"])
    check(digest(train.specification()) == selection["plan"])
    entry = selection["results"][mode]
    check(entry["mode"] == mode and entry["plan"] == selection["plan"])
    net = train.model.Refiner(mode)
    pin = entry["weights"]
    train.head.restore(net, read(train.head.snapshot_path(folder/mode, pin), pin))
    return net.eval().to(device), entry


def predict(root, previous, horizon, older, target):
    torch.set_num_threads(4)
    rows, packets = train.inputs(root, previous, horizon, older, target, ("valid", "replay"), "mps")
    _, _, files = train.data.region.sources(root, previous, horizon, older)
    pins = {}
    for mode in train.model.MODES:
        net, entry = restore(target, mode, "mps")
        valid = train.model.infer(net, *packets["valid"], "mps")
        check(digest(valid) == entry["valid"] and train.model.calibrate(rows["valid"], valid) == entry["calibration"])
        best = train.model.infer(net, *packets["replay"], "mps")
        check(best.keys() <= files["replay"].keys())
        frames = {k: best.get(k) for k in files["replay"]}
        pins[mode] = freeze(target / (mode+".json"), dict(
            chosen=CHOSEN, mode=mode, weights=entry["weights"], cuts=entry["calibration"]["cuts"],
            rows=frames, field_evidence=False, acceptance=False))
        print(mode, len(best), flush=True)
    return freeze(target / "专项预测.json", dict(
        inputs=train.INDEX, chosen=CHOSEN, models=pins, count=len(files["replay"]),
        code=sha256(Path(__file__).read_bytes()).hexdigest(), acceptance=False, field_evidence=False))


def forecasts(target, pin):
    spec = json.loads(read(target / "专项预测.json", pin))
    check(spec["chosen"] == CHOSEN and spec["inputs"] == train.INDEX and spec["count"] == 4318)
    check(spec["code"] == sha256(Path(__file__).read_bytes()).hexdigest())
    check(not spec["field_evidence"] and not spec["acceptance"] and set(spec["models"]) == set(train.model.MODES))
    for mode, token in spec["models"].items():
        forecast = json.loads(read(target / (mode+".json"), token))
        check(forecast["chosen"] == CHOSEN and forecast["mode"] == mode and
              not forecast["field_evidence"] and not forecast["acceptance"])
        yield mode, forecast


def select(forecast, level, position):
    threshold = forecast["cuts"][level]["limit"]
    return {k: r[position] if r and r["score"] > threshold else None for k, r in forecast["rows"].items()}


if __name__ == "__main__":
    os.umask(0o077)
    print(predict(*map(Path, sys.argv[1:])))

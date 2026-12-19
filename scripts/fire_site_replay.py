"""Freeze scores for all comparison arms before opening new labels."""

import argparse
from io import BytesIO
import json
from pathlib import Path
from time import monotonic

import cv2
import torch

from scripts.fire_site_fit import (
    ARMS,
    EPOCHS,
    FITTING,
    calibrate,
    checked,
    decision,
    load,
    model,
    policy,
    predict,
    require,
    seal,
    source,
)
from scripts.fire_site_data import datasets, generate
from scripts.fire_site_external import INPUT

EVAL = "93a6897d5538b64c327de4eb88859cbf9cda50bd3275a8c95284e3382d4cba0b"
DECODE = "d571da81dc5e93d6d1ea08070b20bb182f988a287bca2fa02e5d42d18d43bf5a"


def extra(dest, sets):
    path = dest / "comparison"
    frame = json.loads(checked(path / "decoded.json", DECODE))
    require(frame["inputs"] == INPUT)
    rows = frame["rows"]
    known = {r[key] for _, items in sets.values() for r in items for key in ("digest", "watch")}
    require(not any(r[k] in known for r in rows for k in ("digest", "watch")))
    require(len(rows) == len({r["watch"] for r in rows}) == 111)
    return rows


def candidates(training, selected, device):
    lock = json.loads(checked(training / "selected.json", selected))
    require(json.loads(checked(training / "protocol.json", lock["protocol"])) == policy(device))
    checked(training / "pairs.json", lock["pairs"])
    out = {}
    for arm in ARMS:
        info = lock["results"][arm]
        chosen = info["choice"]
        records = info["history"]
        require([r["epoch"] for r in records] == list(range(1, EPOCHS + 1)) and chosen == decision(records))
        for entry in records:
            if entry["epoch"] % 3 == 0:
                data = checked(training / arm / (str(entry["epoch"]) + ".pt"), entry["model"])
                if entry == chosen:
                    net = model(device)
                    net.load_state_dict(torch.load(BytesIO(data), map_location="cpu", weights_only=True))
                    out[arm] = net, chosen
    require(set(out) == set(ARMS))
    return out


def replay(root, encoded, dest, selected, device):
    torch.set_num_threads(3)
    cv2.setNumThreads(1)
    nets = candidates(dest / "training", selected, device)
    sets = datasets(root, encoded)
    valid = source(root)["valid"]
    external = dest / "comparison"
    cache = dest / "cache"
    rows = extra(dest, sets)
    path = cache / "additional"

    def get(row):
        return checked(external / (row["digest"] + ".watch.jpg"), row["watch"])

    pins = {"additional": generate(path, rows, get)}
    sets["additional"] = external, rows
    for file, pin in [("fitting", FITTING), ("evaluation", EVAL)]:
        pins.update(json.loads(checked(cache / (file + ".json"), pin)))
    reports = {}
    for name in ("valid", "additional", "timeline", "days"):
        rows = sets[name][1]
        images = load(cache / name, rows, pins[name])
        output = []
        for row in rows:
            output.append(dict(digest=row["digest"], watch=row["watch"]))
        for arm, (net, chosen) in nets.items():
            start = monotonic()
            scores = predict(net, images, arm, device)
            if name == "valid":
                check = calibrate(valid, scores)
                require(all(abs(chosen[k] - v) < 1e-5 for k, v in check.items()))
            for item, guess in zip(output, scores, strict=True):
                item[arm] = guess
            print(name, arm, len(rows), round(monotonic() - start, 2), flush=True)
        reports[name] = seal(dest / "forecast" / (name + ".json"), output)
        del images
    print(
        seal(dest / "forecast" / "index.json", dict(selection=selected, inputs=pins, results=reports)),
        flush=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for arg in ("root", "encoded", "dest"):
        parser.add_argument(arg, type=Path)
    parser.add_argument("--selection", required=True)
    parser.add_argument("--device", choices=("mps", "cpu"), default="mps")
    args = parser.parse_args()
    replay(args.root.resolve(), args.encoded, args.dest, args.selection, args.device)

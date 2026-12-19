"""Replay pinned camera input tensors in isolation, before scoring evaluation labels."""

import argparse
from io import BytesIO
import json
from pathlib import Path
import time

import cv2
import numpy as np
import torch

from scripts import fire_site_fit as site
from scripts.fire_micro_fit import ARMS, PAIRS, protocol
from scripts.fire_micro_peaks import decode
from scripts.fire_site_data import checked, checksum, generate, load, require, seal
from scripts.fire_site_replay import EVAL, candidates, extra

BASE = "eac2d19cdf93f05576d608efe8e71268b53965f022892bb9711d15d0d376fc41"
PREVIOUS = "eb4fd7d92c041162686839a924540c1d6056219125b92f72081ba6b73095023c"
SPLITS = ("valid", "additional", "timeline", "days")
NETS = ("history", *ARMS)


def read(folder, name, pin):
    return json.loads(checked(folder / (name + ".json"), pin))


def active(folder, pin):
    plan = read(folder, "selected", pin)
    policy = read(folder, "protocol", plan["policy"])
    source = policy["reference"]["device"]
    require(protocol(source) == policy)
    checked(folder / "pairs.json", PAIRS)
    samples = read(folder, "schedule", plan["schedule"])
    result = {}
    for arm in ARMS:
        record = plan["results"][arm]
        identity = read(folder, arm, record["identity"])
        require(
            identity["schedule"] == plan["schedule"]
            and identity["policy"] == plan["policy"]
        )
        require(len(identity["samples"]) == len(samples))
        chosen = record["choice"]
        require(chosen == site.decision(record["history"]))
        require(
            [r["epoch"] for r in record["history"]] == list(range(1, site.EPOCHS + 1))
        )
        net = site.model("cpu")
        data = checked(folder / arm / (str(chosen["epoch"]) + ".pt"), chosen["model"])
        net.load_state_dict(
            torch.load(BytesIO(data), weights_only=True, map_location="cpu")
        )
        result[arm] = (net, chosen)
    return result


@torch.inference_mode()
def infer(net, images, device):
    net = net.eval().to(device)
    output = [None] * len(images)
    for start in range(0, len(images), 8):
        ids = [
            i
            for i in range(start, min(start + 8, len(images)))
            if images[i] is not None
        ]
        if not ids:
            continue
        batch = torch.from_numpy(np.stack([images[i] for i in ids])).to(device)
        for i, item in zip(
            ids, decode(net(site.normalize(batch, "history"))), strict=True
        ):
            require(
                item["plain"] == item["peaks"][0]
                and item["voted"]["score"] == item["plain"]["score"]
            )
            output[i] = item
    return output


def replay(root, encoded, prior, dest, selected, device):
    cv2.setNumThreads(1)
    torch.set_num_threads(4)
    reference = read(prior / "forecast", "index", PREVIOUS)
    require(reference["selection"] == BASE)
    nets = active(dest / "fit", selected)
    nets["history"] = candidates(prior / "training", BASE, "mps")["history"]
    cache = dest / "cache"
    inputs = {**read(cache, "fitting", site.FITTING), **read(cache, "evaluation", EVAL)}
    groups = site.datasets(root, encoded)
    additional = extra(prior, groups)
    groups["additional"] = prior / "comparison", additional

    def image(row):
        return checked(
            prior / "comparison" / (row["digest"] + ".watch.jpg"), row["watch"]
        )

    inputs["additional"] = generate(cache / "additional", additional, image)
    require(all(inputs[k] == reference["inputs"][k] for k in SPLITS))
    folder = dest / ("replay-" + device)
    policy = dict(
        selection=selected,
        reference=PREVIOUS,
        inputs=inputs,
        device=device,
        scripts={
            name: checksum(Path(__file__).with_name(name + ".py").read_bytes())
            for name in ("fire_micro_peaks", "fire_micro_replay")
        },
    )
    key = seal(folder / "policy.json", policy)
    scores = {}
    for name in SPLITS:
        rows = groups[name][1]
        arrays = load(cache / name, rows, inputs[name])
        scores[name] = {}
        for arm in NETS:
            start = time.monotonic()
            model, choice = nets[arm]
            file = folder / name / (arm + ".json")
            if file.exists():
                # Only resume a sealed result bound to this run and input.
                marker = file.with_suffix(".done")
                if marker.exists():
                    result = json.loads(checked(file, marker.read_text().strip()))
                    require(
                        result["policy"] == key
                        and result["arm"] == arm
                        and result["split"] == name
                    )
                    scores[name][arm] = checksum(file.read_bytes())
                    continue
            outputs = infer(model, arrays, device)
            if name == "valid":
                marks = site.source(root)["valid"]
                verified = site.calibrate(
                    marks,
                    [
                        dict(state="ok", **item["plain"])
                        if item
                        else dict(state="unavailable")
                        for item in outputs
                    ],
                )
                require(all(abs(choice[k] - v) < 1e-5 for k, v in verified.items()))
            pin = seal(file, dict(policy=key, split=name, arm=arm, rows=outputs))
            from scripts.fire_feature_maps import store

            store(file.with_suffix(".done"), pin.encode())
            scores[name][arm] = pin
            print(name, arm, len(rows), round(time.monotonic() - start, 2), flush=True)
        del arrays
    print(
        seal(
            folder / "index.json",
            dict(
                policy=key, pins=scores, limits={a: nets[a][1]["limit"] for a in NETS}
            ),
        ),
        flush=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for name in ("root", "encoded", "prior", "output"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--selection", required=True)
    parser.add_argument("--device", choices=("cpu", "mps"), default="mps")
    args = parser.parse_args()
    replay(
        args.root, args.encoded, args.prior, args.output, args.selection, args.device
    )

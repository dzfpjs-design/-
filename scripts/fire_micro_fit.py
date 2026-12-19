"""Paired size experiment on previously opened HPWREN training images only."""

import argparse
from collections import Counter
import json
from pathlib import Path

import cv2
import torch

from scripts import fire_site_fit as site
from scripts.fire_micro_patch import composite, history_reader, plan
from scripts.fire_site_data import W, checked, checksum, load, require, seal

PAIRS = "5ab7b1c3665c78ee5abcde9d898142a9d5f988fbc2bde1ed72285a7fc184ec83"
ARMS = ("paste", "reduced")


def protocol(device):
    return dict(
        reference=site.policy(device),
        pairs=PAIRS,
        arms=list(ARMS),
        code={
            n: checksum(Path(__file__).with_name(n + ".py").read_bytes())
            for n in ("fire_micro_fit", "fire_micro_patch")
        },
    )


def training_set(rows, data, pools, pairs, schedule, references, arm):
    require(arm in ARMS)
    augmented, images, choices = list(rows), list(data), dict(pairs)
    links, index = {}, []
    widths = Counter()
    for sample in schedule:
        i, j = sample["ids"][0][0], sample["ids"][-1][0]
        require(i not in links)
        box, pos, sham = composite(sample, rows, data, references(j), arm == "reduced")
        idx = len(images)
        # This is an in-memory training pair. No digest or provenance of a real
        # picture is assigned to a generated view. The ordinary negative pool
        # remains unchanged, including for crops without a valid comparison.
        links[i] = idx
        augmented.extend([{"box": box}, {"box": None}])
        images.extend([pos, sham])
        choices[idx] = [(idx + 1, 0, 0)]
        width = (box[2] - box[0]) * W
        widths["under_8" if width < 8 else "8_to_16" if width <= 16 else "wider"] += 1
        index.append(
            dict(
                parent=i,
                background=j,
                positive=checksum(pos.tobytes()),
                sham=checksum(sham.tobytes()),
                box=box,
            )
        )
    # Give each real signal the same sampling mass, even if it lacks donors.
    candidates = [
        [idx for i in pool for idx in (i, links.get(i, i))] for pool in pools[:2]
    ]
    print(arm, "pairs", len(index), "widths", dict(widths), flush=True)
    return (augmented, images, [*candidates, pools[2]], choices), index


def run(root, encoded, output, device):
    cv2.setNumThreads(1)
    torch.set_num_threads(3)
    cache = output / "cache"
    fit = json.loads(checked(cache / "fitting.json", site.FITTING))
    dest = output / "fit"
    groups = site.datasets(root, encoded)
    parts = site.source(root)
    rows = parts["train"]
    folder, inputs = groups["train"]
    data = load(cache / "train", inputs, fit["train"])
    valid = load(cache / "valid", groups["valid"][1], fit["valid"])
    pools, pairs = site.pair_map(rows, data)
    require(seal(dest / "pairs.json", pairs) == PAIRS)
    proposals = list(plan(rows, data, pairs, pools[2]))
    require(proposals)
    schedule = seal(dest / "schedule.json", proposals)
    print(
        "planned",
        len(proposals),
        "donors",
        len({s["ids"][-1][0] for s in proposals}),
        "early",
        sum(rows[s["ids"][0][0]]["t"] < 60 for s in proposals),
        flush=True,
    )
    references = history_reader(
        folder, inputs, data, cache / "train/features.json", fit["train"]
    )
    policy = seal(dest / "protocol.json", protocol(device))
    result = {}
    for arm in ARMS:
        batch, index = training_set(
            rows, data, pools, pairs, proposals, references, arm
        )
        identity = seal(
            dest / (arm + ".json"),
            dict(schedule=schedule, policy=policy, samples=index),
        )
        net = site.fit(dest, identity, arm, *batch, parts["valid"], valid, device)
        result[arm] = dict(identity=identity, **net)
        del batch
    print(
        seal(
            dest / "selected.json",
            dict(policy=policy, schedule=schedule, results=result),
        ),
        flush=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for param in ("root", "encoded", "output"):
        parser.add_argument(param, type=Path)
    parser.add_argument("--device", choices=("mps", "cpu"), default="mps")
    args = parser.parse_args()
    run(args.root, args.encoded, args.output, args.device)

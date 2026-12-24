"""Freeze full development streams for the paired and attenuated local models."""

import argparse

import cv2
import torch

from scripts import fire_plume_faint as model, fire_plume_quality_replay as replay
from scripts.fire_refine_data import code, read, require, seal


def policy(pin, arm):
    require(arm in model.ARMS)
    return dict(
        arm=arm, models=pin, training=model.policy(), step=replay.STEP,
        groups=list(replay.GROUPS),
        code=code("fire_plume_faint_replay", "fire_plume_quality_replay", "fire_plume_scale"),
    )


def run(args, models):
    output = args[-1]
    indexes = {}
    for name in model.ARMS:
        net, _ = model.restore(output, models, name)
        net.to("mps")
        folder = output / name
        dest = folder / "replay"
        pin = seal(dest / "protocol.json", policy(models, name))
        parts = {group: replay.run_group((*args[:-1], folder), net, group, pin)
                 for group in replay.GROUPS}
        indexes[name] = seal(dest / "index.json", dict(policy=pin, parts=parts))
    return seal(output / "replay.json", dict(models=models, indexes=indexes))


def verify(output, models, index):
    record = read(output, "replay", index)
    require(record["models"] == models and set(record["indexes"]) == set(model.ARMS))
    result = {}
    for name in model.ARMS:
        folder = output / name / "replay"
        card = read(folder, "index", record["indexes"][name])
        require(read(folder, "protocol", card["policy"]) == policy(models, name))
        require(set(card["parts"]) == set(replay.GROUPS))
        result[name] = card
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    replay.data.paths(parser)
    parser.add_argument("models")
    *inputs, models = vars(parser.parse_args()).values()
    cv2.setNumThreads(1)
    torch.set_num_threads(4)
    print("index", run(inputs, models), flush=True)

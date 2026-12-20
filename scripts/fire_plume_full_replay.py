"""Freeze existing single-head predictions for each study group before reading marks."""

import argparse

import cv2
import torch

from scripts import fire_plume_full_view as model
from scripts import fire_plume_quality_replay as replay
from scripts.fire_refine_data import code, read, seal, require


def policy(pin):
    return dict(
        model=pin,
        config=model.protocol(),
        groups=list(replay.GROUPS),
        code=code(
            "fire_plume_full_replay", "fire_plume_quality_replay", "fire_plume_scale"
        ),
        step=replay.STEP,
    )


def run(args, pin):
    net, _ = model.restore(args[-1], pin)
    net.to("mps")
    path = args[-1] / "replay"
    config = seal(path / "protocol.json", policy(pin))
    parts = {name: replay.run_group(args, net, name, config) for name in replay.GROUPS}
    return seal(path / "index.json", dict(policy=config, parts=parts))


def verify(output, pin, replayed):
    path = output / "replay"
    result = read(path, "index", replayed)
    require(set(result["parts"]) == set(replay.GROUPS))
    require(read(path, "protocol", result["policy"]) == policy(pin))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    replay.data.paths(parser)
    parser.add_argument("pin")
    *inputs, model_pin = vars(parser.parse_args()).values()
    cv2.setNumThreads(1)
    torch.set_num_threads(3)
    print("index", run(tuple(inputs), model_pin), flush=True)

"""Replay each frozen student on development cameras. No future-frame inputs or teacher model."""

import argparse

import cv2
import torch
from scripts import fire_plume_teacher as teacher
from scripts import fire_plume_quality_replay as replay
from scripts.fire_refine_data import code, read, seal, require


def policy(models, arm):
    require(arm in teacher.ARMS)
    return dict(
        arm=arm,
        models=models,
        training=teacher.protocol(),
        scripts=code(
            "fire_plume_teacher_replay", "fire_plume_quality_replay", "fire_plume_scale"
        ),
        groups=list(replay.GROUPS),
        step=replay.STEP,
        device="mps",
    )


def run(args, models):
    output = args[-1]
    result = {}
    for arm in teacher.ARMS:
        net, _ = teacher.restore(output, models, arm)
        net.to("mps")
        path = output / arm / "replay"
        pin = seal(path / "protocol.json", policy(models, arm))
        parts = {
            key: replay.run_group((*args[:-1], output / arm), net, key, pin)
            for key in replay.GROUPS
        }
        result[arm] = seal(path / "index.json", dict(policy=pin, parts=parts))
    return seal(output / "replay.json", dict(models=models, predictions=result))


def verify(output, models, replayed):
    record = read(output, "replay", replayed)
    require(
        record["models"] == models and set(record["predictions"]) == set(teacher.ARMS)
    )
    groups = {}
    for arm in teacher.ARMS:
        folder = output / arm / "replay"
        index = read(folder, "index", record["predictions"][arm])
        require(read(folder, "protocol", index["policy"]) == policy(models, arm))
        require(set(index["parts"]) == set(replay.GROUPS))
        groups[arm] = index
    return groups


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    replay.data.paths(parser)
    parser.add_argument("models", type=str)
    *paths, models = vars(parser.parse_args()).values()
    cv2.setNumThreads(1)
    torch.set_num_threads(4)
    print("replayed", run(paths, models))

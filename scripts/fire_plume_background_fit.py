"""Learn from causal per-camera contrast using the prior study's identical training schedule."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path

import cv2
import torch

from scripts import fire_plume_background as background
from scripts import fire_plume_teacher as teacher
from scripts.fire_refine_data import checked, checksum, code, read, require, seal

ARM = "background"
MODES = ("short", "extended", "unaligned", "history", "alignment")


def protocol():
    return dict(
        training=teacher.protocol(),
        name=ARM,
        bands=[list(x) for x in background.BANDS],
        code=code(
            "fire_plume_background",
            "fire_plume_background_fit",
            "fire_plume_quality_replay",
            "fire_fine_data",
        ),
        research_only=True,
    )


def load(args, name, labels):
    require(name in ("train", "valid"))
    cam = background.Camera(args, name)
    background.prior.data.fit.aligned(cam.rows, labels)
    arrays = []
    modes = []
    digests = []
    with ThreadPoolExecutor(6) as pool:
        for image, mode in pool.map(cam.frame, range(len(cam.rows))):
            arrays.append(image)
            modes.append(mode)
            digests.append(checksum(image.tobytes()))
    cam.load.cache_clear()
    active = [bool(cam.refs[i]) for i in range(len(cam.rows))]
    require(all(a == (m in MODES[:3]) for a, m in zip(active, modes, strict=True)))
    print(name, len(arrays), Counter(modes), flush=True)
    return (arrays, active, cam.old), dict(
        modes=modes,
        digests=digests,
        identity=[background.site.identity(r) for r in cam.rows],
    )


def train(args, output):
    pin = seal(output / "protocol.json", protocol())
    labels = teacher.source(args[0])
    rows = labels["train"]
    teacher.separate([rows, labels["valid"], labels["timeline"]])
    indices, plan = teacher.schedule(rows)
    data, info = load(args[:-1], "train", rows)
    valid, validation = load(args[:-1], "valid", labels["valid"])
    plan_pin = seal(
        output / "inputs.json",
        dict(protocol=pin, train=info, valid=validation, samples=plan.tolist()),
    )
    result = teacher.fit(
        output,
        data,
        (labels["valid"], *valid[:2]),
        indices,
        rows,
        plan,
        None,
        args[-1],
        pin,
        plan_pin,
        ARM,
        "mps",
    )
    return result


def restore(output, pin):
    folder = output / ARM
    trial = read(folder, "selected", pin)
    require(
        trial["arm"] == ARM and read(output, "protocol", trial["policy"]) == protocol()
    )
    plan = read(output, "inputs", trial["plan"])
    require(plan["protocol"] == trial["policy"])
    require(
        [k["epoch"] for k in trial["history"]] == list(range(1, teacher.EPOCHS + 1))
    )
    step = trial["history"][-1]
    net = teacher.networks.extend(teacher.networks.base.model("cpu"))
    raw = checked(folder / f"{teacher.EPOCHS}.pt", step["model"])
    net.load_state_dict(torch.load(BytesIO(raw), weights_only=True, map_location="cpu"))
    return net.eval(), step["validation"]


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    teacher.base.data.paths(p)
    p.add_argument("dest", type=Path)
    *args, dest = vars(p.parse_args()).values()
    torch.manual_seed(teacher.SEED)
    torch.set_num_threads(4)
    cv2.setNumThreads(1)
    print("trained", train(args, dest))

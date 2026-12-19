"""Private development replay. Freeze proposal positions before any crop training."""

from pathlib import Path
import argparse

import cv2
import torch

from scripts import fire_site_fit as site
from scripts.fire_micro_replay import BASE, PREVIOUS, infer, read
from scripts.fire_site_data import checked, checksum, generate, load, require, seal
from scripts.fire_site_replay import EVAL, candidates, extra

RUNS = {
    "mps": "bd836452961ba54cb7a51cc5dc621655097c6c54f24f2b2bfb1595046ee1ee87",
    "cpu": "d93f95eccfd27e88d84d34989d05bd7dee66999013453660bcdd57d2c1b2c382",
}
ARMS = ("valid", "timeline", "days", "additional")


def code(*names):
    return {
        k: checksum(Path(__file__).with_name(k + ".py").read_bytes()) for k in names
    }


def references(archive, device):
    folder = archive / ("replay-" + device)
    index = read(folder, "index", RUNS[device])
    policy = read(folder, "policy", index["policy"])
    require(policy["device"] == device and policy["reference"] == PREVIOUS)
    require(policy["scripts"] == code("fire_micro_peaks", "fire_micro_replay"))
    return folder, index, policy["inputs"]


def proposals(archive, device, split):
    require(split in ARMS)
    folder, index, _ = references(archive, device)
    result = read(folder / split, "history", index["pins"][split]["history"])
    require(
        (result["arm"], result["policy"], result["split"])
        == ("history", index["policy"], split)
    )
    return result["rows"]


def arrays(out, archive, rows, split):
    cache = out / "cache"
    _, _, inputs = references(archive, "mps")
    _, _, other = references(archive, "cpu")
    require(other == inputs)
    if split != "additional":
        pins = {
            **read(cache, "fitting", site.FITTING),
            **read(cache, "evaluation", EVAL),
        }
        require(pins[split] == inputs[split])
    return load(cache / split, rows, inputs[split])


def prepare(root, encoded, site_dir, archive, out):
    cv2.setNumThreads(1)
    torch.set_num_threads(4)
    groups = site.datasets(root, encoded)
    ext = extra(site_dir, groups)
    folder = site_dir / "comparison"
    _, _, pins = references(archive, "mps")
    require(
        generate(
            out / "cache" / "additional",
            ext,
            lambda r: checked(folder / (r["digest"] + ".watch.jpg"), r["watch"]),
        )
        == pins["additional"]
    )
    net, choice = candidates(site_dir / "training", BASE, "mps")["history"]
    rows = groups["train"][1]
    images = arrays(out, archive, rows, "train")
    values = infer(net, images, "mps")
    result = dict(
        inputs=pins["train"],
        training=BASE,
        weights=choice["model"],
        sources=code("fire_refine_data", "fire_micro_peaks", "fire_micro_replay"),
        rows=values,
    )
    print(seal(out / "proposals.json", result), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for key in ("root", "encoded", "site_dir", "archive", "out"):
        parser.add_argument(key, type=Path)
    prepare(**vars(parser.parse_args()))

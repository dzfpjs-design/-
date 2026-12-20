"""Re-run both calibration sets before scoring the two frozen heads on matching pictures."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
from time import monotonic

import cv2
import torch

from scripts import fire_horizon_train as fit
from scripts.fire_archive_clips import read
from scripts.fire_blind_infer import check, digest, freeze
from scripts.fire_blind_server import private_folder

replay = fit.data.replay
features = fit.data.features
NEW = "f512f4321546a8f8eb65880bd1af222c9d5cead4a65e2fc90c5fd0ecde5bbc98"


class Detector(replay.Detector):
    def __init__(self, root, training):
        model, self.cut = fit.selected(training, NEW)
        self.device = "mps"
        self.net = model.to(self.device)
        self.encoder = (
            features.Backbone(
                read(root / "SmokeyNet/smokeynet.onnx", features.source.PIN)
            )
            .eval()
            .to(self.device)
        )


def compare(old, new, root, previous, folder, cache):
    rows, _ = fit.data.rows(root, previous, folder)
    valid = fit.data.memory(cache, "valid", rows["valid"], fit.PLAN, fit.INDEX["valid"])
    read(old / "同日起点复测/定位训练/chosen.json", replay.SELECTED)
    baseline, prior = fit.head.chosen(
        old / "同日起点复测/定位训练", old / "特征索引", "mps"
    )
    before = fit.validate(baseline, valid)
    after = fit.validate(new.net, valid)
    check(before["background"] == prior and new.cut == after["limit"])
    return dict(old=before, new=after)


def run(root, previous, old, folder, cache):
    torch.set_num_threads(4)
    cv2.setNumThreads(1)
    dest = folder / "回放"
    dest.mkdir(mode=0o700, exist_ok=True)
    private_folder(dest)
    detector = Detector(root, folder / "抗干扰训练")
    calibration = compare(old, detector, root, previous, folder / "补充图像", cache)
    paths = replay.inputs(root, previous)
    spec = dict(
        software={
            Path(f).name: sha256(Path(f).read_bytes()).hexdigest()
            for f in (__file__, replay.__file__)
        },
        selected=NEW,
        previous=replay.SELECTED,
        calibration=calibration,
        encoder=features.source.PIN,
        folds={k: sorted(v) for k, v in paths.items()},
        threshold=detector.cut,
        device="mps",
        block=replay.BLOCK,
        history=False,
        field_evidence=False,
        acceptance=False,
    )
    plan = freeze(dest / "plan.json", spec)
    pins = {"plan": plan}
    with ThreadPoolExecutor(features.BATCH) as pool:
        for part, items in paths.items():
            keys = spec["folds"][part]
            receipts = []
            start = monotonic()
            for n in range(0, len(keys), replay.BLOCK):
                pack = keys[n : n + replay.BLOCK]
                name = f"{part}-{n:04d}.json"
                if (dest / (name + ".sha256")).exists():
                    _, token = replay.verify(dest, plan, pack, name)
                else:
                    guesses = {}
                    for j in range(0, len(pack), features.BATCH):
                        batch = pack[j : j + features.BATCH]
                        rgb = list(
                            pool.map(
                                lambda k: features.pixels(root, (k, items[k])), batch
                            )
                        )
                        guesses.update(zip(batch, detector.predict(rgb), strict=True))
                    token = freeze(dest / name, dict(plan=plan, rows=guesses))
                    freeze(dest / (name + ".sha256"), token)
                receipts.append(token)
                if n % 384 == 0:
                    print(part, n, len(keys), flush=True)
            pins[part] = freeze(
                dest / (part + ".json"), dict(plan=plan, blocks=receipts)
            )
            print(part, "finished", round(monotonic() - start, 2), flush=True)
    return freeze(dest / "index.json", pins)


def load(folder, pin):
    pins = json.loads(read(folder / "index.json", pin))
    plan = json.loads(read(folder / "plan.json", pins["plan"]))
    check(
        plan["selected"] == NEW
        and plan["previous"] == replay.SELECTED
        and plan["block"] == replay.BLOCK
    )
    check(not any(plan[k] for k in ("field_evidence", "acceptance", "history")))
    check(
        plan["software"][Path(__file__).name]
        == sha256(Path(__file__).read_bytes()).hexdigest()
    )
    results = {}
    for part, keys in plan["folds"].items():
        index = json.loads(read(folder / (part + ".json"), pins[part]))
        check(index["plan"] == digest(plan) and keys == sorted(set(keys)))
        rows = {}
        for n, token in zip(
            range(0, len(keys), replay.BLOCK), index["blocks"], strict=True
        ):
            chunk, actual = replay.verify(
                folder, pins["plan"], keys[n : n + replay.BLOCK], f"{part}-{n:04}.json"
            )
            check(actual == token)
            rows.update(chunk)
        check(
            all(
                type(r["prompt"]) is bool
                and r["prompt"] == (r["logit"] > plan["threshold"])
                for r in rows.values()
            )
        )
        results[part] = rows
    return results, plan


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("root", "previous", "old", "folder", "cache"):
        parser.add_argument(key, type=Path)
    print(run(**vars(parser.parse_args())))

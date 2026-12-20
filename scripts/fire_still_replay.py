"""Single-exposure head. Public development replay, with no training/evaluation labels or history passed to the model."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from time import monotonic
import os

import cv2
import numpy as np
import torch

from scripts import fire_still_features as features, fire_still_head as head
from scripts.fire_archive_clips import read
from scripts.fire_blind_infer import check, development, digest, freeze
from scripts.fire_blind_server import private_folder
from scripts import fire_crop_localization as loc

SELECTED = "ab265b5ff986ec0e7886d51870b35cbe2dec8007e964d84f822f8eb0ccf8f485"
BLOCK = 48


def inputs(root, previous):
    all_parts = features.sources(root, previous)
    primary = all_parts.pop("reset")
    external = all_parts.pop("france")
    others = {
        h: str((s.folder / name).relative_to(root))
        for s in development(root)
        for h, name in zip(s.hashes, s.files, strict=True)
        if h not in primary
    }
    targets = dict(reset=primary, france=external)
    for part in ("watch", "clear"):
        folder, manifest, _, _ = loc.SOURCES[part]
        targets[part] = {
            r["digest"]: str(Path(folder) / r["file"]) for r in loc.read(root, manifest)
        }
    targets["context"] = others
    check([len(x) for x in targets.values()] == [208, 1230, 1440, 1440, 1898])
    seen = set(all_parts["train"]) | set(all_parts["valid"])
    for part in targets.values():
        check(not seen.intersection(part))
        seen.update(part)
    return targets


class Detector:
    """Each image must stand alone. This instance has no frame history."""

    def __init__(self, root, training, cache, device):
        read(training / "chosen.json", SELECTED)
        self.net, self.cut = head.chosen(training, cache, device)
        self.encoder = (
            features.Backbone(
                read(root / "SmokeyNet/smokeynet.onnx", features.source.PIN)
            )
            .to(device)
            .eval()
        )
        self.device = device

    @torch.inference_mode()
    def predict(self, images):
        check(1 <= len(images) <= features.BATCH)
        check(
            all(
                x.shape == (features.HEIGHT, features.WIDTH, 3) and x.dtype == np.uint8
                for x in images
            )
        )
        pixels = (
            torch.from_numpy(np.stack(images))
            .to(self.device, torch.float32)
            .permute(0, 3, 1, 2)
        )
        a, b = self.encoder(pixels / 127.5 - 1)
        scores = self.net(a.half().float(), b.half().float())
        result = head.boxmodel.peaks(scores)
        check(len(result) == len(images))
        return [
            dict(logit=row["score"], box=row["box"], prompt=row["score"] > self.cut)
            for row in result
        ]


def verify(folder, plan, ids, name):
    block = head.object_at(folder, name)
    check(block["plan"] == plan and list(block["rows"]) == ids)
    pin = head.object_at(folder, name + ".sha256")
    check(pin == digest(block))
    return block["rows"], pin


def run(root, previous, training, cache, dest, device):
    torch.set_num_threads(4)
    cv2.setNumThreads(1)
    dest.mkdir(mode=0o700, exist_ok=True)
    private_folder(dest)
    targets = inputs(root, previous)
    model = Detector(root, training, cache, device)
    plan = freeze(
        dest / "plan.json",
        dict(
            code=sha256(Path(__file__).read_bytes()).hexdigest(),
            encoder=features.source.PIN,
            selected=SELECTED,
            threshold=model.cut,
            device=device,
            block=BLOCK,
            folds={k: sorted(v) for k, v in targets.items()},
            history=False,
            field_evidence=False,
            acceptance=False,
        ),
    )
    timings = []
    with ThreadPoolExecutor(features.BATCH) as pool:
        for name, items in targets.items():
            start = monotonic()
            keys = sorted(items)
            receipts = []
            for offset in range(0, len(keys), BLOCK):
                file = f"{name}-{offset:04d}.json"
                pack = keys[offset : offset + BLOCK]
                if (dest / (file + ".sha256")).exists():
                    _, pin = verify(dest, plan, pack, file)
                    for key in pack:
                        path = (root / items[key]).resolve()
                        check(path.is_relative_to(root))
                        read(path, key)
                else:
                    rows = {}
                    for j in range(0, len(pack), features.BATCH):
                        group = pack[j : j + features.BATCH]
                        before = monotonic()
                        rgb = list(
                            pool.map(
                                lambda k: features.pixels(root, (k, items[k])), group
                            )
                        )
                        results = model.predict(rgb)
                        timings.append([len(group), monotonic() - before])
                        rows.update(zip(group, results, strict=True))
                    pin = freeze(dest / file, dict(plan=plan, rows=rows))
                    freeze(dest / (file + ".sha256"), pin)
                receipts.append(pin)
                if offset % (BLOCK * 8) == 0:
                    print(name, offset + len(pack), len(keys), flush=True)
            freeze(dest / (name + ".json"), dict(plan=plan, blocks=receipts))
            print(
                name, "finished", len(keys), round(monotonic() - start, 1), flush=True
            )
    if timings:
        print(
            "frames",
            sum(n for n, _ in timings),
            "elapsed",
            round(sum(t for _, t in timings), 2),
            "batch p95",
            round(float(np.quantile([t for _, t in timings], 0.95)), 4),
            flush=True,
        )


def load(dest):
    plan = head.object_at(dest, "plan.json")
    check(
        plan["selected"] == SELECTED
        and plan["code"] == sha256(Path(__file__).read_bytes()).hexdigest()
    )
    check(not any(plan[k] for k in ("field_evidence", "acceptance", "history")))
    parts = {}
    for name in ("reset", "france", "watch", "clear", "context"):
        keys = plan["folds"][name]
        index = head.object_at(dest, name + ".json")
        pins = []
        out = {}
        for i in range(0, len(keys), BLOCK):
            chunk, token = verify(
                dest, digest(plan), keys[i : i + BLOCK], f"{name}-{i:04d}.json"
            )
            pins.append(token)
            out.update(chunk)
        check(index == dict(plan=digest(plan), blocks=pins))
        check(
            all(r["prompt"] == (r["logit"] > plan["threshold"]) for r in out.values())
        )
        parts[name] = out
    return parts


if __name__ == "__main__":
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    for param in ("root", "previous", "training", "cache", "dest"):
        cli.add_argument(param, type=Path)
    cli.add_argument("--device", choices=("cpu", "mps"), default="mps")
    run(**vars(cli.parse_args()))

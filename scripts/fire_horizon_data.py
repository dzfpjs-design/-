"""Strictly separated training and calibration data for the single-exposure smoke head."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import cv2
import numpy as np
import torch

from scripts import fire_still_replay as replay, fire_horizon_source as extra
from scripts.fire_archive_clips import read
from scripts.fire_blind_infer import check, digest, freeze
from scripts.fire_blind_server import private_folder, publish

head = replay.head
features = replay.features
IMAGES = "f3267112bc032027c4a15d63da454f2b530128b9f15d9d51d261443101ac7e7f"
CALIBRATION = {"mostazal", "salaunes"}


def partition(rows):
    valid = [r for r in rows if r["site"] in CALIBRATION]
    days = {r["day"] for r in valid}
    train = [r for r in rows if r["day"] not in days and r["site"] not in CALIBRATION]
    return dict(train=train, valid=valid)


def supplement(folder):
    manifest = json.loads(read(folder / "images.json", IMAGES))
    plan = json.loads(read(folder / "plan.json", manifest["plan"]))
    check(
        plan["training_only"] and not plan["acceptance"] and not plan["field_evidence"]
    )
    check(plan["code"] == sha256(Path(extra.__file__).read_bytes()).hexdigest())
    split = partition(manifest["rows"])
    check([len(split[s]) for s in ("train", "valid")] == [103, 48])
    return split


def rows(root, previous, folder):
    new = supplement(folder)
    parts = {}
    files = {}
    for split in ("train", "valid"):
        base = features.fit_rows(root, split)
        timeline = features.manifest(root / "烟羽专用训练/history", split)
        old = [base[i] for i in head.eligible(base, timeline)]
        files.update({r["digest"]: str(Path("样本库") / r["file"]) for r in old})
        data = [
            dict(r, early=bool(r["box"] and r["t"] <= 60), supplement=False)
            for r in old
        ]
        for r in new[split]:
            path = folder / "frames" / (r["digest"] + ".jpg")
            files[r["digest"]] = str(path.relative_to(root))
            data.append(
                dict(
                    digest=r["digest"],
                    site="sdis_" + r["site"],
                    event=r["day"],
                    group=r["site"] + "_" + r["day"],
                    box=r["box"],
                    supplement=True,
                    early=False,
                    t=None,
                )
            )
        parts[split] = sorted(data, key=lambda x: x["digest"])
    head.ensure_split(parts["train"], parts["valid"])
    check(len(files) == sum(map(len, parts.values())) == 1036)
    for group in replay.inputs(root, previous).values():
        check(not group.keys() & files.keys())
    return parts, files


@torch.inference_mode()
def run(root, previous, folder, cache):
    torch.set_num_threads(3)
    cv2.setNumThreads(1)
    cache.mkdir(mode=0o700, exist_ok=True)
    private_folder(cache)
    parts, files = rows(root, previous, folder)
    plan = freeze(
        cache / "plan.json",
        dict(
            images=IMAGES,
            encoder=features.source.PIN,
            code=sha256(Path(__file__).read_bytes()).hexdigest(),
            torch=str(torch.__version__),
            numpy=np.__version__,
            cv=cv2.__version__,
            device="mps",
            rows=digest(parts),
            training_only=True,
            field_evidence=False,
            acceptance=False,
        ),
    )
    enc = (
        features.Backbone(read(root / "SmokeyNet/smokeynet.onnx", features.source.PIN))
        .eval()
        .to("mps")
    )
    with ThreadPoolExecutor(4) as pool:
        for split, arr in parts.items():
            target = cache / split
            target.mkdir(mode=0o700, exist_ok=True)
            private_folder(target)
            keys = [r["digest"] for r in arr]
            records = []
            for start in range(0, len(arr), 4):
                subset = keys[start : start + 4]
                path = target / f"{start:05d}.npz"
                index = path.with_suffix(".json")
                if index.exists():
                    entry = head.object_at(target, index.name)
                    check(entry["inputs"] == subset and entry["plan"] == plan)
                    features.cache_read(path, entry["digest"], len(subset))
                else:
                    pixels = list(
                        pool.map(lambda k: features.pixels(root, (k, files[k])), subset)
                    )
                    x = (
                        torch.from_numpy(np.stack(pixels))
                        .to("mps", torch.float32)
                        .permute(0, 3, 1, 2)
                    )
                    a, b = [v.half().cpu().numpy() for v in enc(x / 127.5 - 1)]
                    check(np.isfinite(a).all() and np.isfinite(b).all())
                    buf = BytesIO()
                    np.savez(buf, fine=a, deep=b)
                    payload = buf.getvalue()
                    entry = dict(
                        plan=plan, inputs=subset, digest=sha256(payload).hexdigest()
                    )
                    if path.exists():
                        read(path, entry["digest"])
                    else:
                        publish(path, payload)
                    freeze(index, entry)
                records.append(entry)
                if start % 200 == 0:
                    print(split, start, len(arr), flush=True)
            print(
                split,
                freeze(
                    target / "index.json",
                    dict(plan=plan, files=records, id=digest(records)),
                ),
                flush=True,
            )
    print(plan)


def memory(cache, split, rows, plan, pin):
    target = cache / split
    index = json.loads(read(target / "index.json", pin))
    keys = [x["digest"] for x in rows]
    check(
        index["plan"] == plan
        and digest(index["files"]) == index["id"]
        and keys == sorted(set(keys))
    )
    n = len(keys)
    fine = np.empty((n, 256, head.HEIGHT, head.WIDTH), dtype=np.float16)
    deep = np.empty((n, 512, head.HEIGHT // 2, head.WIDTH // 2), dtype=np.float16)
    count = 0
    for items, (a, b) in head.chunks((target, keys, index)):
        stop = count + len(items)
        fine[count:stop], deep[count:stop] = a, b
        count = stop
    check(count == n)
    return rows, fine, deep


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("root", "previous", "folder", "cache"):
        parser.add_argument(name, type=Path)
    run(**vars(parser.parse_args()))

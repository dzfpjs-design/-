"""Image-only supplementation, isolated from site folds and control images in the open archive."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import sys

import cv2
import numpy as np
import torch

from scripts import fire_canopy as net, fire_patch_inputs as data
from scripts.fire_archive_clips import read
from scripts.fire_blind_infer import check, digest, freeze
from scripts.fire_blind_server import private_folder, publish


def signature(image):
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    small = cv2.resize(gray, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32)
    freq = cv2.dct(small)[:8, :8].reshape(-1)[1:]
    bits = int.from_bytes(np.packbits(freq > np.median(freq)).tobytes(), "big")
    return bits, small


def repeated(key, sig, priors):
    b, pixels = sig
    return any(k == key or ((b ^ prior).bit_count() <= 8 and np.abs(pixels - old).mean() <= 5)
               for k, (prior, old) in priors.items())


def source_image(folder, file, key):
    path = (folder / file).resolve(strict=True)
    check(path.is_relative_to(folder.resolve()) and path.stat().st_size <= 20*1024**2)
    img = cv2.imdecode(np.frombuffer(read(path, key), np.uint8),
                       cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION)
    check(img is not None and 0 < img.size <= 48_000_000)
    return img


def choose(root, previous, horizon, older, target, token):
    folder = target / "外部训练"
    manifest = json.loads(read(folder / "images.json", token))
    check(token == "2465bbbc0f976b2f8ddfd1c55b7df48eb5bcadaed31b6690c8341ed71fb58e4b")
    check(manifest["training_only"] and not manifest["field_evidence"] and not manifest["acceptance"])
    rows = sorted(manifest["rows"], key=lambda r: r["digest"])
    check(0 < len(rows) <= 180 and len({r["digest"] for r in rows}) == len(rows))
    _, _, files = data.region.sources(root, previous, horizon, older)
    paths = {k: v for group in files.values() for k, v in group.items()}
    check(len(paths) == 5354)
    with ThreadPoolExecutor(6) as pool:
        seen = dict(zip(paths, pool.map(lambda k: signature(source_image(root, paths[k], k)), paths), strict=True))
    kept, here, excluded = [], {}, Counter()
    for r in rows:
        k = r["digest"]
        sig = signature(source_image(folder, r["file"], k))
        if repeated(k, sig, seen):
            excluded["prior"] += 1
            continue
        if repeated(k, sig, here):
            excluded["similar"] += 1
            continue
        if r["box"] is not None:
            data.pair.valid([[1, r["box"]]])
        here[k] = sig
        # A shared unknown group avoids inventing per-image stations or dates.
        kept.append(dict(digest=k, site="anonymous", event="undated", group="anonymous",
                         supplement=True, t=None, early=False, box=r["box"], file=r["file"]))
    check(len(kept)+sum(excluded.values()) == len(rows))
    return dict(source=token, prior=digest(paths), compared=len(paths), rejected=dict(excluded),
                rows=kept, training_only=True, acceptance=False, field_evidence=False)


@torch.inference_mode()
def extract(root, previous, horizon, older, target, token):
    torch.set_num_threads(2)
    cv2.setNumThreads(1)
    out = target / "外部候选"
    out.mkdir(mode=0o700, exist_ok=True)
    private_folder(out)
    summary = out / "screen.json"
    marker = out / "screen.sha256"
    if marker.exists():
        check(not marker.is_symlink())
        record = json.loads(read(summary, json.loads(marker.read_bytes())))
        check(not summary.is_symlink() and record["source"] == token and record["training_only"])
        check(record["code"] == sha256(Path(__file__).read_bytes()).hexdigest())
    else:
        record = choose(root, previous, horizon, older, target, token)
        record["code"] = sha256(Path(__file__).read_bytes()).hexdigest()
    plan = freeze(summary, record)
    freeze(marker, plan)
    names = {}
    encoder = data.region.features.Backbone(
        read(root / "SmokeyNet/smokeynet.onnx", data.region.features.source.PIN)).eval().to("mps")
    models = {tag: net.load(root / net.HOME / "权重", tag) for tag in sorted(net.MODELS)}
    folder = target / "外部训练"
    for i, r in enumerate(record["rows"]):
        k = r["digest"]
        path = out / (k+".json")
        blob = out / (k+".bin")
        check(not path.is_symlink() and not blob.is_symlink())
        if not path.exists():
            image = source_image(folder, r["file"], k)
            items = data.candidates({n: net.detect(m, image) for n, m in models.items()})
            raw = b""
            if items:
                batch = np.stack([data.crop(image, z["box"])[:, :, ::-1] for z in items])
                a, b = encoder(torch.from_numpy(batch).to("mps", torch.float32).permute(0, 3, 1, 2)/127.5-1.)
                feats = torch.cat((a.flatten(1), b.flatten(1)), dim=1).half().cpu().numpy()
                check(np.isfinite(feats).all())
                raw = feats.astype("<f2", copy=False).tobytes()
            if blob.exists():
                check(read(blob, sha256(raw).hexdigest()) == raw)
            else:
                publish(blob, raw)
            freeze(path, dict(plan=plan, key=k, items=items, data=sha256(raw).hexdigest()))
        data_row = json.loads(path.read_bytes())
        check(data_row["plan"] == plan and data_row["key"] == k)
        read(blob, data_row["data"])
        names[k] = sha256(path.read_bytes()).hexdigest()
        if (i+1) % 24 == 0:
            print(i+1, flush=True)
    print(len(names), sum(bool(r["box"]) for r in record["rows"]), record["rejected"], flush=True)
    return freeze(out / "index.json", dict(plan=plan, files=names, encoder=data.region.features.source.PIN,
                                           detectors=net.MODELS, field_evidence=False, acceptance=False))


def load(target, token):
    folder = target / "外部候选"
    index = json.loads(read(folder/"index.json", token))
    check(index["encoder"] == data.region.features.source.PIN and
          index["detectors"] == {k: list(v) for k, v in net.MODELS.items()})
    plan = json.loads(read(folder/"screen.json", index["plan"]))
    check(plan["training_only"] and not plan["acceptance"] and not plan["field_evidence"])
    check(plan["code"] == sha256(Path(__file__).read_bytes()).hexdigest())
    check({r["digest"] for r in plan["rows"]} == index["files"].keys())
    items, blocks = [], []
    for row in plan["rows"]:
        k = row["digest"]
        d = json.loads(read(folder/(k+".json"), index["files"][k]))
        check(d["plan"] == index["plan"] and d["key"] == k)
        block = np.frombuffer(read(folder/(k+".bin"), d["data"]), "<f2").reshape(len(d["items"]), 24576)
        blocks.append(block)
        items.extend(dict(x, key=k, index=i) for i, x in enumerate(d["items"]))
    check(all(not x["control"] for x in items))
    return plan["rows"], items, torch.from_numpy(np.concatenate(blocks)).to("mps")


if __name__ == "__main__":
    os.umask(0o077)
    print(extract(*map(Path, sys.argv[1:6]), sys.argv[6]))

"""Replay the unchanged wide-frame method on isolated photographs and complete camera days."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from time import monotonic

import torch

from scripts import fire_region_landscape as wide, fire_region_extract as extract
from scripts import fire_region_transfer as transfer, fire_region_compare as study
from scripts.fire_archive_clips import read
from scripts.fire_blind_infer import check, digest, freeze
from scripts.fire_blind_server import private_folder

REPORT = "b8927d34de5b6482f94f105c3cb9a549d328fa39a1182ed0fa4f79373c5eeb39"
BLOCK = 32


def lock(target, paths):
    base = json.loads(read(target / "宽幅对照.json", REPORT))
    result = json.loads(read(target / "宽幅预测.json", base["prediction"]))
    directory = target / "宽幅检测"
    index = json.loads(read(directory / "index.json", result["index"]))
    plan = json.loads(read(directory / "plan.json", index["plan"]))
    check(plan["source"][0] == sha256(Path(wide.__file__).read_bytes()).hexdigest())
    check(result["implementation"] == sha256(Path(transfer.__file__).read_bytes()).hexdigest())
    config = json.loads(read(target / "评分方案.json", result["calibration"]))
    check(config["code"] == sha256(Path(study.model.__file__).read_bytes()).hexdigest())
    files = {tag: paths[tag] for tag in ("france", "clear", "watch")}
    keys = sorted(k for v in files.values() for k in v)
    check(len(keys) == len(set(keys)) == 4110 and not set(keys).intersection(plan["keys"]))
    check(not base["acceptance"] and not base["field_evidence"])
    outputs = target / "宽幅负担"
    outputs.mkdir(mode=0o700, exist_ok=True)
    private_folder(outputs)
    token = freeze(outputs / "plan.json", dict(
        transfer=REPORT, recipe=result["calibration"], cadence=BLOCK,
        keys={tag: sorted(rows) for tag, rows in files.items()}, acceptance=False,
        field_evidence=False, driver=sha256(Path(__file__).read_bytes()).hexdigest()))
    return config, files, outputs, token


def run(root, previous, horizon, target, workers):
    check(1 <= workers <= 12)
    torch.set_num_threads(2)
    wide.cv2.setNumThreads(1)
    config, files, outputs, token = lock(target, wide.replay.inputs(root, previous))
    models = {k: wide.net.load(root / wide.net.HOME / "权重", k) for k in sorted(wide.net.MODELS)}
    detector = extract.replay.Detector(root, horizon / "抗干扰训练")
    check(detector.cut == config["cuts"]["fixed"])
    marks = {}

    def proposals(key):
        raw = read(root / group[key], key)
        batch, size = wide.prepare(wide.net.images.runtime._decode(raw))
        canvas = (0, 0, batch.shape[3], batch.shape[2])
        return {name: wide.pixel.unproject(net.run(None, {"images": batch})[0], canvas, size)
                for name, net in models.items()}

    def process(keys):
        found = dict(zip(keys, pool.map(proposals, keys), strict=True))
        output = {}
        active = {k: rows for k, raw in found.items() if (rows := study.model.proposals(**raw))}
        kept = list(active)
        for i in range(0, len(kept), extract.features.BATCH):
            pack = kept[i:i+extract.features.BATCH]
            images = [extract.features.pixels(root, (k, group[k])) for k in pack]
            maps = extract.predict(detector, images)
            for key, y in zip(pack, maps, strict=True):
                output[key] = study.model.attach(active[key], y, extract.fit.head.boxmodel.ANCHOR)["records"]
        return {k: dict(pair=found[k], local=output.get(k, [])) for k in keys}

    with ThreadPoolExecutor(workers) as pool:
        for name, group in files.items():
            keys = sorted(group)
            for n in range(0, len(keys), BLOCK):
                path = outputs / f"{name}-{n:04d}.json"
                marker = path.with_suffix(".sha256")
                subset = keys[n:n+BLOCK]
                check(not marker.is_symlink() and not path.is_symlink())
                if marker.exists():
                    pin = json.loads(marker.read_bytes())
                    batch = json.loads(read(path, pin))
                    check(batch["plan"] == token and sorted(batch["rows"]) == subset)
                else:
                    started = monotonic()
                    batch = dict(plan=token, rows=process(subset))
                    pin = freeze(path, batch)
                    freeze(marker, pin)
                    print(name, min(len(keys), n+BLOCK), len(keys), round(monotonic()-started, 2), flush=True)
                marks[path.name] = pin
    return freeze(outputs / "index.json", dict(plan=token, blocks=marks))


def decisions(root, previous, target, token):
    config, files, outputs, plan = lock(target, wide.replay.inputs(root, previous))
    index = json.loads(read(outputs / "index.json", token))
    check(index["plan"] == plan)
    out = {}
    for name, receipt in index["blocks"].items():
        check(name == Path(name).name)
        block = json.loads(read(outputs / name, receipt))
        check(block["plan"] == plan and not block["rows"].keys() & out.keys())
        for k, row in block["rows"].items():
            out[k] = study.model.decisions(row["local"], config["cuts"], config["weights"])
    check(out.keys() == set().union(*files.values()))
    return out, freeze(target / "宽幅负担预测.json", dict(index=token, recipe=digest(config), rows=out))


if __name__ == "__main__":
    os.umask(0o077)
    print(run(*map(Path, sys.argv[1:5]), int(sys.argv[5])))

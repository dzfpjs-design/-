"""Replay opened images without feature caches, including a restart and a corrupt-image retry."""

from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from time import perf_counter

import numpy as np
import torch

from scripts import fire_patch_infer as infer, fire_patch_runtime as runtime
from scripts.fire_archive_clips import read
from scripts.fire_blind_infer import check, freeze
from scripts.fire_blind_server import private_folder

BUNDLE = "0ff777c754cc2cb21a52d8b881349589ae85880031cbd2a13fad3bb9c2c1f010"
INDEX = "3824319bce849d23328f9e61e9868e675cf20c89315ccc90d57cd14bd58f4ca7"


def agreed(target):
    raw = {n: infer.select(s, "strict", "before") for n, s in infer.forecasts(target, INDEX)}
    keys = raw["contrast"].keys()
    check(len(keys) == 4318 and all(v.keys() == keys for v in raw.values()))
    return {k: runtime.agree({name: r[k] for name, r in raw.items()}) for k in keys}


def recover(detector, image):
    before = detector.predict(image)
    try:
        detector.predict(b"")
    except ValueError:
        pass
    else:
        raise AssertionError("Empty image accepted")
    check(before == detector.predict(image))


def replay(root, previous, target, limit):
    torch.set_num_threads(2)
    files = runtime.data.region.replay.replay.inputs(root, previous)
    names = {**files["reset"]}
    for tag in ("france", "clear", "watch"):
        names.update({k: files[tag][k] for k in sorted(files[tag])[:32]})
    check(len(names) == 304 and 0 < limit <= 304)
    folder = target / "原图直读"
    folder.mkdir(mode=0o700, exist_ok=True)
    private_folder(folder)
    plan = freeze(folder / "plan.json", dict(
        weights=BUNDLE, keys=sorted(names), device="cpu", threads=torch.get_num_threads(),
        driver=sha256(Path(__file__).read_bytes()).hexdigest(), field_evidence=False, acceptance=False))
    start = perf_counter()
    detector = runtime.Detector(target / "离线候选", BUNDLE, root / runtime.net.HOME / "权重",
                                root / "SmokeyNet/smokeynet.onnx")
    load_ms = (perf_counter()-start)*1000
    keys = sorted(names)
    recover(detector, read(root / names[keys[0]], keys[0]))
    ids, rows = {}, {}
    first = None
    for i, k in enumerate(keys[:limit]):
        file = folder / (k + ".json")
        check(not file.is_symlink())
        if file.exists():
            if i == 0:
                first = detector.predict(read(root / names[k], k))
        else:
            image = read(root / names[k], k)
            start = perf_counter()
            decisions = detector.predict(image)
            latency = (perf_counter()-start)*1000
            freeze(file, dict(plan=plan, image=k, decisions=decisions, ms=latency))
        ids[k] = sha256(file.read_bytes()).hexdigest()
        row = json.loads(read(file, ids[k]))
        check(row["image"] == k and row["plan"] == plan and 0 < row["ms"] < 600000)
        if i == 0 and first is not None:
            check(row["decisions"] == first)
        rows[k] = row
        if (i+1) % 48 == 0:
            print(i+1, flush=True)
    if limit < len(names):
        return freeze(folder / "restart.json", dict(plan=plan, ids=ids))
    predictions = freeze(folder / "index.json", dict(plan=plan, ids=ids))
    # The reference predictions are loaded only after every raw image has been evaluated.
    expected = agreed(target)
    changed = {k: [m for m, v in row["decisions"].items() if v != expected[k][m]] for k, row in rows.items()}
    changed = {k: v for k, v in changed.items() if v}
    latency = [row["ms"] for row in rows.values()]
    result = dict(images=len(rows), load_ms=load_ms, p50=float(np.median(latency)),
                  p95=float(np.percentile(latency, 95)), max_ms=max(latency), changes=changed)
    print(len(changed), round(result["p50"]), round(result["p95"]), flush=True)
    return freeze(folder / "compared.json", dict(index=predictions, reference=INDEX, **result,
                                                 restarted=first is not None, invalid_image_retry=True,
                                                 acceptance=False, field_evidence=False))


if __name__ == "__main__":
    os.umask(0o077)
    print(replay(*map(Path, sys.argv[1:4]), int(sys.argv[4])))

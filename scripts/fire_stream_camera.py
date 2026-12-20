"""Restore box locations omitted by the old summary and bind them to source bytes."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import sys

import cv2
import onnxruntime as ort

from generic_agents import smoke_detector
from scripts import fire_bench as bench, fire_stream_probe as stream
from scripts.fire_blind_infer import check, digest, freeze
from scripts.fire_blind_server import private_folder
from scripts.fire_archive_clips import read


def compare(previous, result):
    single, base = previous["yolo11n"], previous["temporal"]
    check(result["primary"] == single["score"] and result["secondary"] == base["secondary"])
    check(base["alarm"] == single["response"] == (result["primary"] >= bench.THRESHOLD))
    if single["response"]:
        check(single["box"] == result["box"])
    for k in ("primary", "secondary"):
        check(math.isfinite(result[k]) and 0 <= result[k] <= 1)


def run(french, target):
    private_folder(target)
    folder = target/"双模型"
    folder.mkdir(mode=0o700, exist_ok=True)
    private_folder(folder)
    cv2.setNumThreads(1)
    cfg = json.loads((Path.home()/".config/generic-agents/smoke-runtime.json").read_bytes())
    model = bench.SmokeDetector(cfg["GA_SMOKE_PRIMARY_ONNX"], cfg["GA_SMOKE_SECONDARY_ONNX"],
                                primary_sha256=bench.PRIMARY, secondary_sha256=bench.SECONDARY)
    frames = stream.opening.load(french/"法国", french/"法国判读", "france")
    check(len(frames) == stream.COUNTS["camera"])
    plan = freeze(folder/"plan.json", dict(
        originals=sorted(frames), primary=bench.PRIMARY, secondary=bench.SECONDARY,
        opencv=cv2.__version__, ort=ort.__version__, code=sha256(Path(__file__).read_bytes()).hexdigest(),
        detector=sha256(Path(smoke_detector.__file__).read_bytes()).hexdigest(), **stream.FLAGS))

    def acquire(key):
        path = folder/(key+".json")
        check(not path.is_symlink())
        if not path.exists():
            image = smoke_detector._decode(read(frames[key]["path"], key))
            p, a, s, b = model._scores(image)
            row = dict(box=a, primary=p, secondary_box=b, secondary=s)
            freeze(path, dict(plan=plan, key=key, row=row, binding=digest(row)))
        packet = stream.safe(path)
        check(packet["plan"] == plan and packet["key"] == key and packet["binding"] == digest(packet["row"]))
        compare(frames[key]["decisions"], packet["row"])
        return key, digest(packet)

    with ThreadPoolExecutor(3) as pool:
        ids = dict(pool.map(acquire, sorted(frames)))
    return freeze(folder/"index.json", dict(plan=plan, ids=ids, **stream.FLAGS))


if __name__ == "__main__":
    os.umask(0o077)
    print(run(*map(Path, sys.argv[1:])))

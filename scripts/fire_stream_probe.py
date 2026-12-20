"""Re-score only three previously opened development streams, without online effects."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from itertools import islice
import json
import os
from pathlib import Path
import sys
from time import perf_counter

import torch

from scripts import fire_burst_fog as fog, fire_opening_score as opening
from scripts import fire_revisit_cadence as clips, fire_station_runtime as local
from scripts.fire_blind_infer import check, digest, freeze
from scripts.fire_blind_server import private_folder
from scripts.fire_archive_clips import read

BUNDLE = "ae17d4a96ffac366b5f09b23756a2dddb0e91d828412fe0975dac6e96af0b1de"
COUNTS = dict(camera=584, video=2626, weather=3600)
CHUNK = 48
FLAGS = dict(acceptance=False, field_evidence=False, deploy=False)


def inputs(root, previous, french, part):
    if part == "camera":
        frames = opening.load(french/"法国", french/"法国判读", "france")
        for key in sorted(frames):
            yield key, read(frames[key]["path"], key)
    elif part == "video":
        for name, meta, items in clips.source.exposures(root, previous):
            for row, raw in clips.source.frames(root, meta, items):
                if clips.usable(name, row["frame"]):
                    yield row["jpeg"], raw
    else:
        check(part == "weather")
        for _, frames in sorted(fog.load(root).items()):
            for row, raw in clips.source.ordered(frames):
                yield row["jpeg"], raw


def safe(path):
    check(not path.is_symlink() and path.is_file())
    return json.loads(path.read_bytes())


def unpack(packet, plan, key):
    check(packet["plan"] == plan and packet["key"] == key)
    check(set(packet["outputs"]) == set(local.MODES))
    check(digest(packet["outputs"]) == packet["binding"])
    return packet["outputs"]


def run(root, previous, french, station, target, part, workers, limit):
    check(part in COUNTS and 1 <= workers <= 12 and 0 < limit <= COUNTS[part])
    torch.set_num_threads(1)
    private_folder(target)
    folder = target/part
    folder.mkdir(mode=0o700, exist_ok=True)
    private_folder(folder)
    plan = freeze(folder/"plan.json", dict(
        bundle=BUNDLE, code=sha256(Path(__file__).read_bytes()).hexdigest(),
        part=part, count=COUNTS[part], workers=workers, torch=str(torch.__version__), **FLAGS))
    model = local.Local(station/"离线复核", BUNDLE, root/local.core.net.HOME/"权重",
                        root/"SmokeyNet/smokeynet.onnx")

    def evaluate(entry):
        key, raw = entry
        path = folder/(key+".json")
        check(not path.is_symlink() and sha256(raw).hexdigest() == key)
        if not path.exists():
            then = perf_counter()
            outputs = model.predict(raw)
            elapsed = perf_counter()-then
            freeze(path, dict(key=key, plan=plan, outputs=outputs, binding=digest(outputs), ms=elapsed*1000))
        packet = safe(path)
        unpack(packet, plan, key)
        return key, digest(packet)

    source = inputs(root, previous, french, part)
    ids, order = {}, []
    start = folder/"restart.json"
    check(not start.is_symlink())
    restart = safe(start) if start.exists() else None
    if restart:
        check(restart["plan"] == plan and len(restart["order"]) == CHUNK)
    with ThreadPoolExecutor(workers) as pool:
        while len(order) < limit:
            group = list(islice(source, min(CHUNK, limit-len(order))))
            check(group)
            batch = dict(group)
            for key, token in pool.map(evaluate, batch.items()):
                check(ids.setdefault(key, token) == token)
            order.extend(k for k, _ in group)
            if len(order) == CHUNK and restart:
                check(restart["order"] == order and restart["ids"] == ids)
                key, raw = group[0]
                packet = json.loads(read(folder/(key+".json"), ids[key]))
                check(model.predict(raw) == unpack(packet, plan, key))
            if len(order) % (CHUNK*5) == 0 or len(order) == limit:
                print(part, len(order), len(ids), flush=True)
    if limit == CHUNK:
        return freeze(start, dict(plan=plan, ids=ids, order=order, **FLAGS))
    check(limit == COUNTS[part] and next(source, None) is None)
    return freeze(folder/"index.json", dict(plan=plan, ids=ids, order=order,
                                           resumed=CHUNK if restart else 0, **FLAGS))


if __name__ == "__main__":
    os.umask(0o077)
    print(run(*map(Path, sys.argv[1:6]), sys.argv[6], *map(int, sys.argv[7:])))

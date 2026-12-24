"""Local investigation of region support on the previously opened Sage development runs."""
import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from hashlib import sha256
import json
from multiprocessing import get_context
import os
from pathlib import Path
from time import perf_counter
from types import SimpleNamespace

from scripts import fire_bench, fire_canopy, fire_sage as sage, fire_sage_control as control
from scripts import fire_sage_control_days as days, fire_sage_regions as regions
from scripts import fire_sage_region_score as rules
from scripts.fire_blind_infer import digest, freeze
from scripts.fire_blind_server import private_folder
from scripts.fire_joint_archive import read, require


PAIRS = "1dce3bc4d236c2e924445093fc3a612823d48d79a29c2a1d34f89768ddb4b82a"
TILES = "b8a9df03fa24b5af43693c4c5c385a170e61e411f2ac06d789ed0549126c93ef"
SCALES = ("near", "wide")
MODEL = "raccoon"


def reuse(archive):
    folder = archive / "分区"
    index = json.loads(read(folder / "index.json", pin=TILES))
    plan = regions.read(folder / "plan.json", index["job"])
    items = [SimpleNamespace(key=k, tile=t) for k, t in plan["inputs"]]
    _, scores = rules.outputs(folder, items)
    return {item.key: (item.tile, scores[item.key]) for item in items}


def population(root, joint, old, archive):
    records = json.loads(read(old / "paired.json", pin=PAIRS))["rows"]
    for row, pair in zip(records, control.comparison(root, joint), strict=True):
        require(all(row[k] == v for k, v in control.identity(pair).items()), "Different photo pairing")
        source, group, stamp, folder, now, prior, _ = pair
        previous = dict(prior, stamp=stamp - row["gap"])
        yield source, group, stamp, folder, now, previous, control.regions(row["actual"]), None

    pairs, saved, baseline = days.inputs(root, archive / "连续")
    grids = days.recover(root, old, pairs, saved, 0)
    for (folder, now, prior), saved_row, original in zip(pairs, saved, baseline, strict=True):
        yield ("day", now["group"], now["stamp"], folder, now, prior,
               sorted(grids.get(now["digest"], ())), (saved_row, original))


def prepare(root, joint, old, archive):
    reuse_map = reuse(archive)
    frames, jobs, existing = [], {}, {}
    for src, group, at, folder, now, prior, indices, extra in population(root, joint, old, archive):
        key = now["digest"]
        require(key not in jobs and (not indices or prior is not None), "Duplicate or unpaired observation")
        frames.append(dict(source=src, group=group, at=at, key=key, tiles=indices,
                           previous=[prior["stamp"], prior["digest"]] if prior else None))
        prior_tile, prior_scores = reuse_map.get(key, (None, None))
        if extra:
            prior_tile, prior_scores = extra[0]["box"], extra[0]["scores"]
        work = []
        for i in indices:
            if prior_tile == sage.box(i):
                existing.setdefault(key, {})[str(i)] = {s: prior_scores[s][MODEL] for s in SCALES}
            else:
                work.append(i)
        jobs[key] = (folder, now["file"], key, work)
    require(len(frames) == 3492, "Wrong input count")
    return frames, jobs, existing


def start(folder):
    global detector
    detector = fire_canopy.load(folder, MODEL)
    require(detector.get_providers() == ["CPUExecutionProvider"], "Unexpected backend")


def infer(task):
    folder, filename, key, indices = task
    image = fire_bench._decode(fire_bench._read(folder, dict(file=filename, sha256=key)))
    h, w = image.shape[:2]
    values = {}
    for index in indices:
        tile = sage.box(index)
        candidate = {}
        for scale in SCALES:
            rect = regions.crop(tile, w, h, regions.SCALES[scale])
            x, y, u, v = rect
            proposals = fire_canopy.detect(detector, image[y:v, x:u])
            candidate[scale] = regions.select(proposals, rect, w, h, tile)
        values[str(index)] = candidate
    return values


def validate(values, indices):
    require(set(values) == {str(i) for i in indices}, "Unexpected camera cell")
    for cell, proposals in values.items():
        require(set(proposals) == set(SCALES), "Lost crop comparison")
        x, y, u, v = sage.box(int(cell))
        for value in proposals.values():
            if value is not None:
                score, (l, t, r, b) = value
                require(.001 <= score <= 1 and 0 <= l < r <= 1 and 0 <= t < b <= 1
                        and x <= (l+r)/2 <= u and y <= (t+b)/2 <= v, "Wrong proposal location")


def verify(path, token, key, indices):
    doc = json.loads(read(path))
    data = doc["values"]
    require(doc["checksum"] == digest([token, key, data]), "Changed crop checkpoint")
    validate(data, indices)
    return data


def run(root, joint, old, archive, output, workers=0):
    import cv2
    import numpy
    import onnxruntime

    require(type(workers) is int and 0 <= workers <= 12, "Worker limit")
    output.mkdir(mode=0o700, exist_ok=True)
    private_folder(output)
    cache = output / "photos"
    cache.mkdir(mode=0o700, exist_ok=True)
    private_folder(cache)
    frames, jobs, existing = prepare(root, joint, old, archive)
    spec = dict(research=True, field_evidence=False, acceptance=False, pairs=PAIRS, days=days.INDEX,
                earlier=TILES, inputs=frames, model=fire_canopy.MODELS[MODEL][2],
                policy=dict(primary="new-both", fallback="all if predecessor not scored",
                            min_score=.5, min_iou=.3, order="lower confidence descending, then tile index",
                            scales={s:regions.SCALES[s] for s in SCALES}, first="first prompt in observed window"),
                program={p.name:sha256(p.read_bytes()).hexdigest() for p in
                         map(Path, (__file__, fire_bench.__file__, fire_canopy.__file__, regions.__file__))},
                versions=[cv2.__version__, numpy.__version__, onnxruntime.__version__], reused=digest(existing))
    token = freeze(output / "plan.json", spec)
    todo, results = [], {}
    for key, job in jobs.items():
        if not job[3]:
            continue
        file = cache / (key + ".json")
        if file.exists():
            results[key] = verify(file, token, key, job[3])
        else:
            todo.append(job)
    if todo:
        require(workers and not (output / "proposals.json").exists(), "Incomplete crop run")
        print("photos", len(todo), "cells", sum(len(j[3]) for j in todo),
              "reused", sum(map(len, existing.values())), flush=True)
        start_at = perf_counter()
        with ProcessPoolExecutor(workers, initializer=start, mp_context=get_context("spawn"),
                                 initargs=(root / fire_canopy.HOME / "权重",)) as pool:
            work = {pool.submit(infer, job):job for job in todo}
            for n, future in enumerate(as_completed(work), 1):
                _, _, key, indices = work[future]
                values = future.result()
                validate(values, indices)
                freeze(cache / (key + ".json"), dict(values=values, checksum=digest([token, key, values])))
                results[key] = values
                if n % 50 == 0 or n == len(work):
                    print(n, "/", len(work), round(perf_counter()-start_at, 1), flush=True)
    for row in frames:
        key = row["key"]
        row["scores"] = {**results.get(key, {}), **existing.get(key, {})}
        validate(row["scores"], row["tiles"])
    freeze(output / "proposals.json", dict(token=token, frames=frames))
    return frames


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("root", "joint", "old", "archive", "output"):
        parser.add_argument(arg, type=Path)
    parser.add_argument("--workers", type=int, default=0)
    run(**vars(parser.parse_args()))

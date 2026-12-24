"""Recover late-joining and earlier unpaired frames without restarting the original comparison."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
from multiprocessing import get_context
import os
from pathlib import Path

from scripts import fire_plume_dual_crop as crop, fire_plume_dual_history as history
from scripts.fire_blind_infer import freeze, digest
from scripts.fire_blind_server import private_folder
from scripts.fire_joint_archive import require


def extend(root, joint, old, archive, output, workers=0):
    start = crop.run(root, joint, old, archive, output)
    existing = {r["key"]:r for r in start if r["source"] == "window"}
    pairs, grids = history.complete(root, old, output)
    cache = output / "earlier"
    cache.mkdir(mode=0o700, exist_ok=True)
    private_folder(cache)
    camera, todo = [], []
    plan = freeze(output / "extend-plan.json", dict(
        current=sha256((output / "proposals.json").read_bytes()).hexdigest(),
        earlier=sha256((output / "long-grid.json").read_bytes()).hexdigest(),
        code=sha256(Path(__file__).read_bytes()).hexdigest(), field_evidence=False))
    for folder, now, previous in pairs:
        key = now["digest"]
        cells = grids.get(key, [])
        row = dict(source="window", group=now["group"], at=now["stamp"], key=key, tiles=cells,
                   previous=[previous["stamp"], previous["digest"]] if previous else None)
        camera.append(row)
        path = cache / (key + ".json")
        if key in existing:
            saved = existing.pop(key)
            require(all(saved[k] == v for k,v in row.items()), "Mismatched grid")
            row["scores"] = saved["scores"]
        elif not cells:
            row["scores"] = {}
        elif path.exists():
            row["scores"] = crop.verify(path, plan, key, cells)
        else:
            todo.append((row, (folder, now["file"], key, cells)))
    require(not existing, "Camera association lost")
    if todo:
        require(0 < workers <= 12 and not (output / "complete.json").exists(), "Incomplete early replay")
        print("additional frames", len(todo), "cells", sum(len(task[3]) for _,task in todo), flush=True)
        with ProcessPoolExecutor(workers, initializer=crop.start, mp_context=get_context("spawn"),
                                 initargs=(root / crop.fire_canopy.HOME / "权重",)) as pool:
            for n, ((row, job), values) in enumerate(zip(todo, pool.map(
                    crop.infer, [job for _,job in todo]), strict=True), 1):
                _, _, key, cells = job
                crop.validate(values, cells)
                freeze(cache / (key + ".json"), dict(values=values, checksum=digest([plan, key, values])))
                row["scores"] = values
                if not n % 25 or n == len(todo):
                    print(n, "/", len(todo), flush=True)
    result = camera + [r for r in start if r["source"] != "window"]
    require(len(result) == len({r["key"] for r in result}) == 4260, "Wrong extended population")
    freeze(output / "complete.json", dict(binding=plan, frames=result))
    return result


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("root", "joint", "old", "archive", "output"):
        parser.add_argument(arg, type=Path)
    parser.add_argument("--workers", type=int, default=0)
    extend(**vars(parser.parse_args()))

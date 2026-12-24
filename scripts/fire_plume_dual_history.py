"""Extend the opened development comparison back to the beginning of each camera log."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
import json
from multiprocessing import get_context
import os
from pathlib import Path

from scripts import fire_plume_dual_crop as crop, fire_sage as sage
from scripts.fire_sage_control import inputs, regions
from scripts.fire_joint_archive import read, require
from scripts.fire_blind_infer import freeze, digest
from scripts.fire_blind_server import private_folder


def plan(root):
    rows = json.loads(read(inputs(root, "window"), pin=sage.CA_PIN))
    only = ("digest", "group", "stamp", "site", "file", "size")
    pairs = sage.select([{k:r[k] for k in only} for r in rows], "all")
    require(len(pairs) == len({r["digest"] for r, _ in pairs}) == 1105, "Incomplete archive")
    return [(root / "样本库", row, before) for row, before in pairs]


def earlier(old):
    rows = json.loads(read(old / "paired.json", pin=crop.PAIRS))["rows"]
    result = {r["current"]: r for r in rows if r["source"] == "window"}
    require(len(result) == 337, "Missing prior responses")
    return result


def complete(root, old, output, workers=0):
    private_folder(output)
    cache = output / "long"
    cache.mkdir(exist_ok=True, mode=0o700)
    private_folder(cache)
    pairs, prior = plan(root), earlier(old)
    binding = freeze(output / "long-plan.json", dict(model=sage.PIN, threshold=sage.THRESHOLD,
                     earlier=crop.PAIRS, timeline=sage.CA_PIN, field_evidence=False, blind=False,
                     code=[sha256(Path(f).read_bytes()).hexdigest() for f in (__file__,sage.__file__)],
                     inputs=[[n["digest"], b["digest"] if b else None] for _, n, b in pairs]))
    grids, todo = {}, []
    for folder, row, before in pairs:
        key = row["digest"]
        path = cache / (key + ".json")
        image = folder / row["file"]
        require(image.resolve().is_relative_to(folder), "Out of scope")
        read(image, limit=16000000, pin=key)
        if before is None:
            require(key not in prior, "Missing pair")
            continue
        if key in prior:
            ref = prior[key]
            require([ref["previous"], ref["group"], ref["stamp"]] ==
                    [before["digest"], row["group"], row["stamp"]], "Changed timestamp")
            grids[key] = regions(ref["actual"])
        elif path.exists():
            packet = json.loads(read(path))
            require(packet["checksum"] == digest([binding, key, packet["scores"]]), "Changed grid")
            grids[key] = regions(packet["scores"])
        else:
            todo.append((folder, row, before))
    if todo:
        require(0 < workers <= 5 and not (output / "long-grid.json").exists(), "Incomplete long replay")
        print("remaining", len(todo), flush=True)
        with ProcessPoolExecutor(workers, mp_context=get_context("spawn"), initializer=sage.init,
                                 initargs=(root / "SmokeyNet/smokeynet.onnx",)) as pool:
            for i, (task, result) in enumerate(zip(todo, pool.map(sage.infer, todo), strict=True), 1):
                key, scores = task[1]["digest"], result["scores"]
                grids[key] = regions(scores)
                freeze(cache / (key + ".json"), dict(scores=scores, checksum=digest([binding, key, scores])))
                if i % 50 == 0 or i == len(todo):
                    print("saved", i, "/", len(todo), flush=True)
    require(len(grids) == 1066, "Missing prior frames")
    freeze(output / "long-grid.json", dict(binding=binding, grids=grids))
    return pairs, grids


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("root", "old", "output"):
        parser.add_argument(arg, type=Path)
    parser.add_argument("--workers", type=int, default=0)
    complete(**vars(parser.parse_args()))

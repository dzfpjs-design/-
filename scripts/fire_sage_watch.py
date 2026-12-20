"""Continuous development workload for the original-resolution region experiments."""

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from hashlib import sha256
import json
from multiprocessing import get_context
from pathlib import Path
from time import perf_counter

from scripts import fire_sage as sage, fire_sage_onnx, fire_canopy
from scripts import fire_blind_infer as archive, fire_crop_localization as sources
from scripts import fire_sage_regions as regions
from scripts.fire_blind_infer import check, digest, freeze

PARTS = ("watch", "clear")
BLOCK = 12


def inputs(root):
    pairs = []
    for part in PARTS:
        folder, name, _, _ = sources.SOURCES[part]
        batch = sources.read(root, name)
        check(len(batch) == 1440 and len({x["group"] for x in batch}) == 1)
        pairs.extend(
            ((root / folder).resolve(), current, prior)
            for current, prior in sage.select(batch, "all")
        )
    check(len({now["digest"] for _, now, _ in pairs}) == len(pairs))
    return pairs


def init(root):
    sage.init(root / "SmokeyNet/smokeynet.onnx")
    regions.start(root / fire_canopy.HOME / "权重")


def predict(group):
    from scripts import fire_bench

    result = []
    for folder, now, prior in group:
        key = now["digest"]
        if prior is None:
            fire_bench._read(folder, dict(file=now["file"], sha256=key))
            result.append(dict(key=key, paired=False, box=None, scores=None))
            continue
        top = sage.infer((folder, now, prior))
        tile = top["best"]
        scores = None
        if tile:
            scores = regions.infer(regions.Input(folder, now["file"], key, tile))[
                "scores"
            ]
        result.append(
            dict(key=key, paired=True, peak=top["peak"], box=tile, scores=scores)
        )
    return result


def plan(pairs):
    flags = archive.recipe(False)
    for module in (sage, fire_sage_onnx, fire_canopy, regions):
        p = Path(module.__file__)
        flags["sources"][p.name] = sha256(p.read_bytes()).hexdigest()
    flags["sources"][Path(__file__).name] = sha256(
        Path(__file__).read_bytes()
    ).hexdigest()
    return dict(
        sources=[sources.PINS[sources.SOURCES[x][1]] for x in PARTS],
        frames=[[n["digest"], p["digest"] if p else None] for _, n, p in pairs],
        recipe=flags,
        models={k: fire_canopy.MODELS[k][2] for k in regions.TARGETS},
        acceptance=False,
        field_evidence=False,
    )


def load(folder, i, job, group):
    path = folder / f"{i:04d}.json"
    if not path.exists():
        return None
    check(not path.is_symlink())
    obj = json.loads(path.read_bytes())
    rows = obj["rows"]
    check(
        obj["checksum"] == digest([job, i, rows]) and len(group) == len(rows),
        "Invalid watch checkpoint",
    )
    for row, (_, now, prior) in zip(rows, group, strict=True):
        check(row["key"] == now["digest"] and row["paired"] == (prior is not None))
        check((row["box"] is not None) == (row["scores"] is not None))
    return rows


def run(root, folder, workers):
    check(1 <= workers <= 8)
    folder.mkdir(exist_ok=True, mode=0o700)
    archive.private_folder(folder)
    pairs = inputs(root)
    job = freeze(folder / "plan.json", plan(pairs))
    blocks = [pairs[i : i + BLOCK] for i in range(0, len(pairs), BLOCK)]
    todo = {i: b for i, b in enumerate(blocks) if load(folder, i, job, b) is None}
    if todo:
        check(not (folder / "index.json").exists())
        began = perf_counter()
        with ProcessPoolExecutor(
            max_workers=workers,
            mp_context=get_context("spawn"),
            initializer=init,
            initargs=(root,),
        ) as pool:
            futures = {pool.submit(predict, b): i for i, b in todo.items()}
            for count, f in enumerate(as_completed(futures), 1):
                i = futures[f]
                rows = f.result()
                freeze(
                    folder / f"{i:04d}.json",
                    dict(rows=rows, checksum=digest([job, i, rows])),
                )
                if count % 4 == 0 or count == len(todo):
                    print(
                        f"Saved {len(blocks) - len(todo) + count}/{len(blocks)} in {perf_counter() - began:.1f}s",
                        flush=True,
                    )
    sealed = [load(folder, i, job, b) for i, b in enumerate(blocks)]
    check(all(sealed))
    print(
        freeze(folder / "index.json", dict(job=job, blocks=[digest(b) for b in sealed]))
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--workers", type=int, default=4)
    run(**vars(parser.parse_args()))

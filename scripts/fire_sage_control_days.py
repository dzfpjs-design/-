"""Measure review load, never a false-alarm rate, on two previously opened days."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
import json
from multiprocessing import get_context
import os
from pathlib import Path

from scripts import fire_sage_watch as watch, fire_sage as sage
from scripts.fire_blind_infer import digest, freeze
from scripts.fire_blind_server import private_folder
from scripts.fire_crop_localization import episodes
from scripts.fire_joint_archive import read, require
from scripts.fire_sage_control import regions

INDEX = "e65e2616b19fd0a04751b6bbc0916a0e3cb2993c795b4e142573dfd3796bbc68"


def inputs(root, archive):
    index = json.loads(read(archive / "index.json", pin=INDEX))
    plan = watch.regions.read(archive / "plan.json", index["job"])
    pairs = watch.inputs(root)
    require(not plan["acceptance"] and not plan["field_evidence"] and
            plan["recipe"]["weights"][0] == sage.PIN and plan["recipe"]["thresholds"][0] == sage.THRESHOLD
            and plan["frames"] == [[n["digest"], p["digest"] if p else None] for _, n, p in pairs],
            "Unrelated camera replay")
    # The old plan binds an older dual-detector stack. Do not attribute that output
    # to today's executable. Recheck the exact Sage preprocessing and engine.
    for module in (sage, watch.fire_sage_onnx, watch):
        path = Path(module.__file__)
        require(sha256(path.read_bytes()).hexdigest() == plan["recipe"]["sources"][path.name],
                "Different inference code")
    saved, baseline = [], []
    blocks = (pairs[i:i+watch.BLOCK] for i in range(0, len(pairs), watch.BLOCK))
    for i, (expected, group) in enumerate(zip(index["blocks"], blocks, strict=True)):
        records = watch.load(archive, i, index["job"], group)
        require(records and digest(records) == expected, "Changed day")
        saved.extend(records)
    for part in watch.PARTS:
        baseline.extend(watch.sources.read(root, watch.sources.SOURCES[part][2])["records"])
    for pair, old, base in zip(pairs, saved, baseline, strict=True):
        folder, now, prev = pair
        require((now["digest"], now["stamp"], now["group"]) == (base["key"], base["stamp"], base["group"])
                and (old["box"] is not None) == (old.get("peak", 0) > sage.THRESHOLD)
                and (not base["alarm"] or base["dual"]), "Wrong archived response")
        path = folder / now["file"]
        require(path.resolve().is_relative_to(folder), "Out of scope")
        read(path, limit=16000000, pin=now["digest"])
    return pairs, saved, baseline


def recover(root, output, pairs, saved, workers):
    todo = {old["key"]: (pair, old) for pair, old in zip(pairs, saved, strict=True) if old["box"]}
    require(len(todo) == 203 and 0 <= workers <= 5, "Invalid day cohort")
    cache = output / "daily"
    cache.mkdir(mode=0o700, exist_ok=True)
    private_folder(cache)
    plan = freeze(output / "day-input.json", dict(index=INDEX, model=sage.PIN, keys=list(todo),
                  code=sha256(Path(__file__).read_bytes()).hexdigest(), field_evidence=False))
    missing = [key for key in todo if not (cache / (key+".json")).exists()]
    if missing:
        require(workers > 0, "Missing day checkpoints")
        with ProcessPoolExecutor(workers, initializer=sage.init, mp_context=get_context("spawn"),
                                 initargs=(root / "SmokeyNet/smokeynet.onnx",)) as pool:
            for n, (key, result) in enumerate(zip(missing, pool.map(sage.infer, [todo[k][0] for k in missing]),
                                                   strict=True), 1):
                require(result["peak"] == todo[key][1]["peak"] and result["best"] == todo[key][1]["box"],
                        "Peak failed to reproduce")
                freeze(cache / (key+".json"), dict(values=result["scores"],
                       hash=digest([plan, key, result["scores"]])))
                if not n % 20:
                    print("saved", n, "/", len(missing), flush=True)
    grids = {}
    for key, (_, old) in todo.items():
        row = json.loads(read(cache / (key+".json")))
        values = row["values"]
        hits = regions(values)
        require(row["hash"] == digest([plan, key, values]) and max(values) == old["peak"] and hits
                and sage.box(values.index(max(values))) == old["box"], "Wrong complete grid")
        grids[key] = set(hits)
    return grids


def workload(records):
    spans = episodes(records)
    return dict(frames=sum(r["reported"] for r in records),
                added=sum(r["reported"] and not r["base"] for r in records),
                spans=len(spans), new_spans=sum(not s["had_base"] for s in spans))


def count(pairs, saved, baseline, grids):
    history = {}
    methods = {"existing": [], "all": [], "new": []}
    eligible = 0
    for (_, now, prev), old, base in zip(pairs, saved, baseline, strict=True):
        g, at = now["group"], now["stamp"]
        previous = history.get((g, prev["stamp"], prev["digest"])) if prev else None
        tiles = grids.get(old["key"], set()) if old["paired"] else None
        if tiles is not None:
            history[g, at, now["digest"]] = tiles
        eligible += int(previous is not None)
        # With no prior decision, keep every responding tile for review.
        for name, include in (("existing", False), ("all", bool(tiles)),
                              ("new", bool((tiles or set()) - (previous or set())))):
            methods[name].append(dict(group=g, stamp=at, reported=bool(base["dual"]) or include,
                                      base=bool(base["dual"])))
    return dict(eligible=eligible, frames=len(pairs), paired=len(history), response=len(grids),
                methods={k:workload(v) for k,v in methods.items()}, false_alarm_rate=None,
                field_evidence=False)


if __name__ == "__main__":
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    for name in ("root", "archive", "output"):
        cli.add_argument(name, type=Path)
    cli.add_argument("--workers", type=int, default=0)
    args = cli.parse_args()
    private_folder(args.output)
    pairs, saved, baseline = inputs(args.root, args.archive)
    grids = recover(args.root, args.output, pairs, saved, args.workers)
    result = count(pairs, saved, baseline, grids)
    print(freeze(args.output / "day-summary.json", result))

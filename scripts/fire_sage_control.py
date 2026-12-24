"""Does Sage still respond if its two input frames are identical? Development archives only."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
import json
from multiprocessing import get_context
import os
from pathlib import Path

import numpy as np

from scripts import fire_joint_archive as joint, fire_sage as sage, fire_sage_score
from scripts.fire_blind_infer import freeze, prior
from scripts.fire_blind_server import private_folder
from scripts.fire_joint_archive import read, require


JOINT = "626e35799eae639323f3ac7c2c3686d1cb477832fd2a67905f71e5b4a4fe03e4"
OLD = {
    "window": "dc1e15453b377f6425148bcd56a50750f5d8cb8bdc9327dc85dab8215b108d9d",
    "france50": "9414f9f7622dc7c24f11e4952eea31035771584e9411ed03ed7c08bff735366f",
}


def comparison(root, archive):
    """Select paired development frames from pinned inputs, never use a label to select a pair."""
    scores = json.loads(read(archive / "scores.json", pin=JOINT))
    for group in joint.CAMERAS:
        seq = joint.camera(archive / "archive" / group)
        doc = json.loads(read(archive / (group + ".json"), pin=scores["outputs"][group]))
        require(doc["view"] == seq.key and doc["binding"] == scores["binding"], "Wrong view")
        history = []
        for frame, stamp, digest, name in zip(doc["rows"], seq.epochs, seq.hashes, seq.files, strict=True):
            require((stamp, digest) == (frame["epoch"], frame["sha256"]), "Wrong current frame")
            now = dict(file=name, digest=digest, size=[3072, 2048])
            ref = prior(history, stamp, now["size"], digest)
            history.append((stamp, now["size"], digest, now))
            baseline = frame["smokeynet"]
            if ref is None:
                require(baseline is None, "Missing pair")
                continue
            require((stamp-ref[0], ref[2]) == (baseline["gap"], baseline["previous"]), "Wrong prior")
            yield "joint", group, stamp, seq.folder, now, ref[3], baseline
    for mode, pin in OLD.items():
        base = root / ("样本库" if mode == "window" else "追加日期")
        manifest = inputs(root, mode)
        _, pairs = sage.evaluate_inputs(manifest, mode)
        cached = json.loads(read(root / "SmokeyNet" / (mode + ".forecast.json"), pin=pin))
        require(cached["plan"]["model"] == sage.PIN, "Wrong model")
        for saved, (now, previous) in zip(cached["outputs"], pairs, strict=True):
            fire_sage_score.verify(saved, now, previous)
            if previous is not None:
                yield mode, now["group"], now["stamp"], base, now, previous, dict(
                    score=saved["peak"], box=saved["best"], response=saved["response"],
                    gap=saved["dt"], scores=saved["scores"])


def inputs(root, mode):
    return root / ("烟羽专用训练/history/timeline.json" if mode == "window" else "追加日期/inputs.json")


def identity(pair):
    mode, group, stamp, _, now, previous, base = pair
    return dict(source=mode, group=group, stamp=stamp, current=now["digest"], previous=previous["digest"],
                gap=base["gap"], reference=sage.fingerprint(base))


def regions(values):
    scores = np.asarray(values, dtype=np.float32)
    require(scores.shape == (45,) and np.isfinite(scores).all() and ((scores >= 0) & (scores <= 1)).all()
            and scores.tolist() == values, "Invalid tile probabilities")
    return np.flatnonzero(scores > sage.THRESHOLD).tolist()


def validate(record, key, baseline):
    result = record["result"]
    require(record["id"] == key and record["hash"] == sage.fingerprint([key, result]), "Broken checkpoint")
    regions(result["still"])
    hits = regions(result["actual"])
    peak = int(np.argmax(result["actual"]))
    require(bool(hits) == baseline["response"] and result["actual"][peak] == baseline["score"]
            and (sage.box(peak) if hits else None) == baseline["box"]
            and result["actual"] == baseline.get("scores", result["actual"]), "Changed reference result")
    return result


def infer(task):
    base, now, previous = task
    # Reuse archived real-pair grids where available. Never pass answers to the network.
    still = sage.infer((base, now, now))["scores"]
    return still, sage.infer((base, now, previous))["scores"] if previous else None


def run(root, archive, output, workers=0):
    require(0 <= workers <= 5 and sage.THRESHOLD == .9, "Wrong configuration")
    output.mkdir(mode=0o700, exist_ok=True)
    private_folder(output)
    cache = output / "grid"
    cache.mkdir(mode=0o700, exist_ok=True)
    private_folder(cache)
    pairs = list(comparison(root, archive))
    ids = [identity(pair) for pair in pairs]
    require(len(ids) == len({(i["source"], i["group"], i["stamp"]) for i in ids}) == 612, "Wrong population")
    spec = dict(research=True, field_evidence=False, blind=False, model=sage.PIN, threshold=sage.THRESHOLD,
                control="current_twice", sources=[JOINT, *OLD.values()], pairs=ids,
                implementation=[sha256(Path(f).read_bytes()).hexdigest() for f in
                                (__file__, sage.__file__)])
    binding = freeze(output / "plan.json", spec)
    todo, results = [], {}
    for info, pair in zip(ids, pairs, strict=True):
        _, _, _, folder, now, before, baseline = pair
        key = sage.fingerprint([binding, info])
        file = cache / (key + ".json")
        if file.exists():
            results[key] = validate(json.loads(read(file)), key, baseline)
        else:
            task = (folder.resolve(), now, None if "scores" in baseline else before)
            todo.append((key, file, baseline, task))
    if todo:
        require(workers, "Incomplete control run")
        print("resume", len(results), "remaining", len(todo), flush=True)
        with ProcessPoolExecutor(workers, mp_context=get_context("spawn"), initializer=sage.init,
                                 initargs=(root / "SmokeyNet/smokeynet.onnx",)) as pool:
            for (key, file, baseline, _), (still, actual) in zip(
                    todo, pool.map(infer, [t[-1] for t in todo]), strict=True):
                result = dict(actual=actual if actual is not None else baseline["scores"], still=still)
                record = dict(id=key, result=result, hash=sage.fingerprint([key, result]))
                results[key] = validate(record, key, baseline)
                freeze(file, record)
                if len(results) % 20 == 0 or len(results) == len(pairs):
                    sage.save(output / "progress.json", dict(done=len(results), total=len(ids)))
                    print("saved", len(results), flush=True)
    rows = [dict(**info, **results[sage.fingerprint([binding, info])]) for info in ids]
    freeze(output / "paired.json", dict(binding=binding, rows=rows))
    return rows


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("archive", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    run(args.root, args.archive, args.output, args.workers)

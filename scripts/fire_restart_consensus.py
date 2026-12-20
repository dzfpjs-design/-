"""Matched full-frame 8.1 and 8.0 smoke-box agreement. Public development frames only."""

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from hashlib import sha256
import json
from multiprocessing import get_context
import os
from pathlib import Path

from scripts.fire_blind_infer import check, development, freeze
from scripts.fire_blind_server import private_folder

RESET_PIN = "440ec3b62b372267d7075416e4f2912ddb3209e93f58e6776f8e9f3641774c9f"
STILLS_PIN = "0c394810577518980ff0a93cec78ac440125b47ed75d8ab7e652f60d7b4e1c40"
STILLS_INDEX = "d9e8a1555cc73fe37cdd5f610f4c0d23e3fa686c5e1b17696bea2439230d60a7"
BASE, WEAK, AREA, OVERLAP = 0.50, 0.20, 0.15, 0.50
MODELS = ("raccoon", "quokka")


def valid(proposals):
    check(isinstance(proposals, list) and len(proposals) <= 8)
    previous = 1
    for score, box in proposals:
        check(type(score) in (int, float) and 0.001 <= score <= previous)
        check(
            isinstance(box, list)
            and len(box) == 4
            and all(type(k) in (int, float) for k in box)
        )
        x, y, u, v = box
        check(0 <= x < u <= 1 and 0 <= y < v <= 1)
        previous = score


def area(box):
    return (box[2] - box[0]) * (box[3] - box[1])


def iou(a, b):
    intersection = max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(
        0, min(a[3], b[3]) - max(a[1], b[1])
    )
    return intersection / (area(a) + area(b) - intersection)


def decide(raccoon, quokka):
    """Never replace an existing 8.1 alert. A corroborated box is a review cue only."""
    valid(raccoon)
    valid(quokka)
    if raccoon and raccoon[0][0] >= BASE:
        return dict(base81=raccoon[0], agreement=raccoon[0])
    best = None
    for p, a in raccoon:
        if p < WEAK or area(a) >= AREA:
            continue
        for q, b in quokka:
            if q < WEAK or area(b) >= AREA or iou(a, b) < OVERLAP:
                continue
            score = min(p, q)
            if best is None or score > best[0]:
                best = [
                    score,
                    [(x * p + y * q) / (p + q) for x, y in zip(a, b, strict=True)],
                ]
    return dict(base81=None, agreement=best)


def verified(path, pin):
    check(path.is_file() and not path.is_symlink())
    raw = path.read_bytes()
    check(sha256(raw).hexdigest() == pin, "Input digest differs")
    return json.loads(raw)


def subset(sequences, inputs):
    by_key = {s.key: s for s in sequences}
    selected = {}
    for entry in inputs:
        seq = by_key.pop(entry["id"])
        check(seq.video is None)
        first = seq.epochs.index(entry["epochs"][0])
        part = slice(first, first + len(entry["epochs"]))
        check(
            list(seq.epochs[part]) == entry["epochs"]
            and list(seq.hashes[part]) == entry["sha256"]
        )
        for key, name in zip(seq.hashes[part], seq.files[part], strict=True):
            check(key not in selected)
            selected[key] = (seq.folder, name)
    return selected


def france(root, files):
    from scripts import fire_canopy as net, fire_canopy_stills as stills

    folder = root / net.HOME / stills.FOLDER
    plan = verified(folder / "plan.json", STILLS_PIN)
    index = verified(folder / "index.json", STILLS_INDEX)
    check(index["plan"] == STILLS_PIN and len(index["blocks"]) == (len(files) + 7) // 8)
    check(plan["models"] == json.loads(json.dumps(net.MODELS)))
    check(plan["source"] == sha256(stills.serialize(files)).hexdigest())
    check(plan["code"][1] == sha256(Path(net.__file__).read_bytes()).hexdigest())
    check(plan["ort"] == net.ort.__version__ and plan["cv"] == net.cv2.__version__)
    result = {}
    for n, pin in enumerate(index["blocks"]):
        batch = verified(folder / f"{n:04}.json", pin)
        check(batch["plan"] == STILLS_PIN)
        for record, source in zip(batch["rows"], files[n * 8 : n * 8 + 8], strict=True):
            key = source["key"]
            check(record["key"] == key and key not in result)
            result[key] = {k: record["candidates"][k] for k in MODELS}
    return result


def init(folder):
    from scripts import fire_canopy as net

    global experts
    experts = {name: net.load(folder, name) for name in MODELS}


def predict(batch):
    from scripts import fire_canopy as net
    from scripts.fire_bench import _read

    predictions = {}
    for key, (folder, file) in batch:
        raw = _read(folder, dict(file=file, sha256=key))
        image = net.images.runtime._decode(raw)
        predictions[key] = {k: net.detect(model, image) for k, model in experts.items()}
    return predictions


def infer(folder, weights, selected, binding, workers):
    data = list(sorted(selected.items()))
    jobs = {}
    outputs = {}
    for n in range(0, len(data), 8):
        batch = data[n : n + 8]
        path = folder / f"part-{n // 8:03}.json"
        marker = path.with_suffix(".sha256")
        check(not marker.is_symlink() and not path.is_symlink())
        if marker.exists():
            prior = verified(path, json.loads(marker.read_bytes()))
            check(
                not path.is_symlink()
                and prior["plan"] == binding
                and set(prior["rows"]) == dict(batch).keys()
            )
            outputs.update(prior["rows"])
        else:
            jobs[path] = batch
    if jobs:
        with ProcessPoolExecutor(
            max_workers=workers,
            initializer=init,
            initargs=(weights,),
            mp_context=get_context("spawn"),
        ) as pool:
            todo = {pool.submit(predict, batch): path for path, batch in jobs.items()}
            for task in as_completed(todo):
                path = todo[task]
                rows = task.result()
                check(rows.keys() == dict(jobs[path]).keys())
                pin = freeze(path, dict(rows=rows, plan=binding))
                freeze(path.with_suffix(".sha256"), pin)
                outputs.update(rows)
                print("checked", len(outputs), "/", len(data), flush=True)
    check(outputs.keys() == selected.keys())
    return outputs


def run(root, plan, out, workers):
    from scripts import fire_canopy as net, fire_canopy_stills as stills
    from scripts.fire_bench import _read

    check(1 <= workers <= 3)
    out.mkdir(mode=0o700, exist_ok=True)
    private_folder(out)
    selected = subset(development(root), verified(plan, RESET_PIN)["inputs"])
    records = stills.records(root)
    check(len(selected) == 208 and len(records) == 1230)
    files = {r["key"]: (root, r["file"]) for r in records}
    check(not files.keys() & selected.keys())
    sample = {r["key"]: files[r["key"]] for r in records[::100] + [records[-1]]}
    weights = root / net.HOME / "权重"
    binding = freeze(
        out / "plan.json",
        dict(
            selection=RESET_PIN,
            cache=STILLS_INDEX,
            manifest=STILLS_PIN,
            base=BASE,
            evidence=WEAK,
            maximum_area_exclusive=AREA,
            iou=OVERLAP,
            models=net.MODELS,
            source=[
                sha256(Path(p).read_bytes()).hexdigest()
                for p in (__file__, net.__file__, net.images.runtime.__file__)
            ],
            method="preserve-81-else-max-min-80-81-weighted-box",
            probes=sorted(sample),
            field_evidence=False,
            acceptance=False,
            training=False,
        ),
    )
    for key, (folder, name) in (selected | files).items():
        _read(folder, dict(file=name, sha256=key))
    cached = france(root, records)
    replay = infer(out, weights, selected | sample, binding, workers)
    check(all(replay[key] == cached[key] for key in sample), "Cache probe mismatch")
    combined = cached | replay
    check(len(combined) == 1438)
    predictions = {k: decide(**row) for k, row in combined.items()}
    pin = freeze(out / "predictions.json", predictions)
    return freeze(
        out / "receipt.json",
        dict(
            plan=binding,
            predictions=pin,
            frames=len(predictions),
            external=1230,
            reset=208,
            probes=len(sample),
            field_evidence=False,
            acceptance=False,
        ),
    )


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    for n in ("root", "plan", "out"):
        parser.add_argument(n, type=Path)
    parser.add_argument("--workers", type=int, choices=(1, 2, 3), default=3)
    options = parser.parse_args()
    print(run(options.root.resolve(), options.plan, options.out, options.workers))

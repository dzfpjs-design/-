"""Replay open fitting data through the same H.264 gateway and five-view local detectors."""
import argparse
import json
import multiprocessing
import subprocess
import sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path

from PIL import Image

from scripts import fire_feature_maps as data, fire_multibox_replay as replay
from scripts.fire_feature_maps import checked, digest, seal, store
from scripts.fire_onset import require

PARTS = ("train", "valid")


def dates(rows):
    return {date for row in rows for date in (
        row["group"][:8], datetime.fromtimestamp(row["stamp"], timezone.utc).strftime("%Y%m%d"))}


def separate(*collections):
    days, seen, groups = set(), set(), set()
    for rows in collections:
        stamps = dates(rows)
        ids = {r["digest"] for r in rows}
        clips = {r["group"] for r in rows}
        require(rows and len(ids) == len(rows) and not (
            stamps & days or ids & seen or clips & groups), "Photo, group or day overlap")
        days.update(stamps)
        seen.update(ids)
        groups.update(clips)


def select(rows):
    """Labelled positives and two earlier comparison frames per group. No unknown positives."""
    history = defaultdict(list)
    chosen = []
    for row in rows:
        if row["target"] and row["box"]:
            chosen.append(row)
        elif not row["target"] and not row["box"] and row["t"] < -300:
            history[row["group"]].append(row)
    for pool in history.values():
        for second in (-1200, -600):
            if pool:
                best = min(pool, key=lambda x:(abs(x["t"]-second), x["digest"]))
                chosen.append(best)
                pool.remove(best)
    return sorted(chosen, key=lambda x:x["digest"])


def sources(root):
    full = {name:data.manifest(root, name, labels=True) for name in PARTS}
    archive = json.loads(checked(root/"跟踪核验/inputs.json", replay.pc.batch.INPUTS))
    separate(*full.values(), archive)
    return {name:select(items) for name, items in full.items()}


def render(root, out):
    """This process does not initialize the detector stack."""
    parts = replay.parts
    folder = (root/"样本库").resolve()

    def views(row):
        key = row["digest"]
        source = (folder/row["file"]).resolve()
        require(source.is_relative_to(folder), "Unexpected source")
        size = tuple(row["size"])
        with Image.open(BytesIO(checked(source, key))) as image:
            require(image.size == size and image.getexif().get(274, 1) == 1, "Wrong geometry")
            frame, _ = parts.keyframe(parts.even(image.convert("RGB")))
        photo = frame.to_image().crop((0, 0, *size))
        hashes = []
        for i, window in enumerate(parts.windows(size)):
            _, jpeg = parts.render(photo.crop(window), parts.PROFILES["normal"])
            hashes.append(store(out/"views"/key/f"{i}.jpg", jpeg))
        return key, dict(size=list(size), images=hashes)

    with ThreadPoolExecutor(4) as pool:
        inputs = dict(pool.map(views, (r for rows in sources(root).values() for r in rows)))
    print(seal(out/"inputs.json", inputs), flush=True)


def spec():
    return dict(code=digest(Path(__file__).read_bytes()), codec=replay.parts.method(),
                model=replay.snapshot(), sources={k:data.FILES[k][2] for k in PARTS},
                archive=replay.pc.batch.INPUTS)


def validate(rows, inputs):
    selected = {x["digest"]:x["size"] for part in rows.values() for x in part}
    require(inputs.keys() == selected.keys() and all(v["size"] == selected[k] and len(v["images"]) == 5
            for k,v in inputs.items()) and len({v["images"][0] for v in inputs.values()}) == len(inputs),
            "Wrong training panel")


def run(root, out, workers):
    require(1 <= workers <= 8, "Choose 1 to 8 workers")
    protocol = seal(out/"spec.json", spec())
    receipt = out/"inputs.sha256"
    if not receipt.exists():
        child = subprocess.run([sys.executable, "-B", "-m", "scripts.fire_extent_replay",
                                "render", str(root), str(out)], stdout=subprocess.PIPE,
                               check=True, timeout=1200)
        store(receipt, child.stdout.strip())
    pin = receipt.read_text()
    inputs = json.loads(checked(out/"inputs.json", pin))
    validate(sources(root), inputs)
    print("input", len(inputs), flush=True)
    tasks = ((out, protocol, meta, [out/"views"/k/f"{i}.jpg" for i in range(5)])
             for k,meta in inputs.items())
    results = {}
    with ProcessPoolExecutor(workers, mp_context=multiprocessing.get_context("spawn"),
                             initializer=replay.initialize, initargs=(root,)) as pool:
        for key, sha in pool.map(replay.infer, tasks):
            require(key not in results, "Shared output")
            results[key] = sha
            if len(results) % 20 == 0:
                print("verified", len(results), flush=True)
    require(len(results) == len(inputs), "Incomplete inference")
    return seal(out/"index.json", dict(spec=protocol, inputs=pin, outputs=results))


def load(root, out, pin):
    index = json.loads(checked(out/"index.json", pin))
    require(json.loads(checked(out/"spec.json", index["spec"])) == json.loads(json.dumps(spec())),
            "Changed training detector")
    rows = sources(root)
    inputs = json.loads(checked(out/"inputs.json", index["inputs"]))
    validate(rows, inputs)
    files = dict(index["outputs"])
    views = {}
    for key, meta in inputs.items():
        for i, sha in enumerate(meta["images"]):
            checked(out/"views"/key/f"{i}.jpg", sha)
        gateway = meta["images"][0]
        record = replay.controls.checkpoint(out/"rows"/(gateway+".json"))
        require(digest(record) == files.pop(gateway), "Output changed")
        result = json.loads(record)
        replay.validate(result, meta, index["spec"])
        views[key] = result["views"]
    require(not files, "Unexpected detections")
    return rows, views


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("mode", choices=("render", "replay"))
    cli.add_argument("root", type=Path)
    cli.add_argument("out", type=Path)
    cli.add_argument("--workers", type=int, default=4)
    args = cli.parse_args()
    if args.mode == "render":
        render(args.root, args.out)
    else:
        print(run(args.root, args.out, args.workers), flush=True)

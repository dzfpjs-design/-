"""Checkpointed offline construction of causal inputs. No access to a live source."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from time import perf_counter
import zlib

import cv2
import numpy as np

from scripts import fire_patch_history as history
from scripts.fire_feature_maps import checked, digest, seal, store
from scripts.fire_prior_cues import require
from scripts import fire_ring_replay as replay
from scripts import fire_native_windows

SETS = ("train", "valid", "timeline", "days")


def protocol():
    return dict(source=[replay.INDEX, replay.DAYS], cv=cv2.__version__, numpy=np.__version__,
                code={Path(f).name: digest(Path(f).read_bytes()) for f in
                      (history.__file__, __file__, fire_native_windows.__file__, replay.__file__)})


def batch(folder, rows, warm, indices, dest):
    index = dest / "index.json"
    identity = [rows[i]["watch"] for i in (*warm, *indices)]
    if index.exists():
        record = json.loads(index.read_bytes())
        require(record["identity"] == identity and [r["i"] for r in record["frames"]] == indices)
        return record["frames"]
    memory, frames = [], []
    for i in warm + indices:
        row = rows[i]
        raw = checked(folder / (row["digest"] + ".watch.jpg"), row["watch"])
        begin = perf_counter()
        image = history.decode(raw, row)
        memory = [f for f in memory if image.stamp - f.stamp <= max(history.AGES) + history.SLOP]
        if i in indices:
            state, clocks, features = history.maps(image, memory)
            duration = int(1000 * (perf_counter() - begin))
            pin = None if features is None else store(dest / str(i), zlib.compress(features.tobytes(), 1))
            frames.append(dict(i=i, state=state, stamp=image.stamp, watch=row["watch"], refs=clocks,
                               sha=pin, shard=dest.name, ms=duration))
        memory.append(image)
    seal(index, dict(identity=identity, frames=frames))
    return frames


def build(opened, output, workers):
    cv2.setNumThreads(1)
    seal(output / "source.json", protocol())
    for name in SETS:
        folder, rows = opened[name]
        dest = output / name
        work = list(replay.chunks(rows))

        def run(job):
            n, (warm, indices) = job
            return batch(folder, rows, warm, indices, dest / str(n))

        records = []
        with ThreadPoolExecutor(workers) as pool:
            for completed, data in enumerate(pool.map(run, enumerate(work)), 1):
                records.extend(data)
                if completed % 12 == 0:
                    print(name, completed, "/", len(work), flush=True)
        records.sort(key=lambda x: x["i"])
        verify(rows, records)
        print(name, seal(dest / "frames.json", records), len(records),
              sum(r["state"] == "ready" for r in records), flush=True)


def verify(rows, records):
    for i, (item, record) in enumerate(zip(rows, records, strict=True)):
        require(record["i"] == i and item["watch"] == record["watch"] and item["stamp"] == record["stamp"])
        require(all(t < record["stamp"] for t in record["refs"]))
        require((record["state"] == "ready") == bool(record["sha"]))


def features(source, record):
    if not record["sha"]:
        return None
    raw = checked(source / record["shard"] / str(record["i"]), record["sha"])
    return np.frombuffer(zlib.decompress(raw), np.uint8).reshape((*history.SIZE[::-1], 4))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument("output", type=Path)
    cli.add_argument("--workers", default=8, type=int)
    args = cli.parse_args()
    material, _ = replay.setup(args.root, args.root / "远景烟羽解码训练-1218")
    build(material, args.output, args.workers)

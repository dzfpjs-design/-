"""Local, label-free motion extraction from opened camera sequences, with checked resume."""
import argparse
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
import json
import multiprocessing
from pathlib import Path
import zlib

import cv2
import numpy as np
from scripts import fire_cite_window as cite, fire_motion_frames as frames
from scripts import fire_onset as onset, fire_subspace as model
from scripts.fire_feature_maps import checked, digest, seal, store
from scripts.fire_onset import require

MAIN = ("train","valid","learn","ridge","timeline","fresh","extra","watch","clear")
BLOCK = 96


def identity():
    return dict(sources={m.__name__:digest(Path(m.__file__).read_bytes()) for m in
                (model, onset, frames, frames.source, cite, cite.boxes)}, code=digest(Path(__file__).read_bytes()),
                opencv=cv2.__version__, numpy=np.__version__, block=BLOCK)


def citation(root):
    return root/"首烟与连续值守实测-0130/人工核验"


def panels(root, part):
    if part == "cite":
        folder = citation(root)
        for key,(record, images, _, _) in cite.opened(folder).items():
            require(record["split"] in ("train","val"), "Unopened clip")
            rows = [dict(file=im["file"], digest=im["sha256"], stamp=stamp["epoch"], group=key)
                    for im, stamp in zip(images, record["frames"], strict=True)]
            require(all(b["stamp"]>a["stamp"] for a,b in zip(rows,rows[1:])), "Camera clock changed")
            yield folder, rows
    else:
        require(part in MAIN, "Unsupported panel")
        folder, rows = frames.dataset(root, part)
        for group in frames.source.partition(rows):
            yield folder, group


def plan(root, parts):
    used = set()
    for part in parts:
        part_digests = set()
        for folder, group in panels(root,part):
            require(len({r["group"] for r in group})==1 and
                    all(type(r["stamp"]) is int for r in group), "Mixed camera")
            keys = {r["digest"] for r in group}
            require(not keys.intersection(used | part_digests), "Repeated camera source")
            part_digests.update(keys)
            for start in range(0,len(group),BLOCK):
                i = max(0, start-model.HISTORY)
                chunk = group[i:start+BLOCK]
                yield part, folder, chunk, start-i
        used.update(part_digests)


def block_id(part, rows, offset, spec):
    return digest(onset.serialize([part,rows,offset,spec]))


def path(out, part, key):
    return out/part/(key+".z")


def validate(records, rows, offset):
    require(len(records) == len(rows)-offset, "Missing output")
    for i,entry in enumerate(records, offset):
        require((entry["key"],entry["stamp"]) == (rows[i]["digest"],rows[i]["stamp"]),
                "Detached time or photo")
        n = len(entry["history"])
        require(n <= min(i,model.HISTORY) and entry["history"] == [r["digest"] for r in rows[i-n:i]]
                and len(set([entry["key"], *entry["history"]])) == n+1, "Not an immediate history")
        k = entry["registered"]
        state = "history" if n < model.MIN_HISTORY else ("unstable" if k < model.MIN_HISTORY else "available")
        require(0 <= k <= n and state == entry["state"] and
                set(entry["outputs"]) == ({"mean","adaptive"} if state == "available" else set()),
                "Missing exposure state")
        for result in entry["outputs"].values():
            require(len(result["choices"]) <= len(model.SCALES)*model.LIMIT, "Unbounded positions")


def recover(file, pin, key, rows, offset):
    payload = json.loads(zlib.decompress(checked(file,pin)))
    require(payload["batch"] == key, "Changed extraction")
    validate(payload["rows"], rows, offset)
    return payload["rows"]


def extract(task):
    out, spec, part, folder, rows, offset = task
    key = block_id(part, rows, offset, spec)
    dest = path(out, part, key)
    receipt = dest.with_suffix(".sha256")
    if not dest.exists():
        history = model.History()
        records = []
        for i, row in enumerate(rows):
            if part == "cite":
                image = cite.boxes.read(folder, dict(file=row["file"], sha=row["digest"]))
            else:
                file = (folder/row["file"]).resolve()
                require(file.is_relative_to(folder.resolve()), "Unexpected archive path")
                image = checked(file, row["digest"])
            observation = history.observe(model.photo(image,row))
            if i >= offset:
                records.append(observation)
        validate(records,rows,offset)
        compressed = zlib.compress(onset.serialize(dict(batch=key, rows=records)), level=1)
        store(receipt, digest(compressed).encode("ascii"))
        store(dest, compressed)
    pin = receipt.read_text()
    recover(dest, pin, key, rows, offset)
    return part,key,pin,len(rows)-offset


def boot():
    cv2.setNumThreads(1)
    cv2.ocl.setUseOpenCL(False)


def run(root, out, parts, workers):
    require(1 <= workers <= 12, "Invalid worker count")
    spec = seal(out/"spec.json", identity())
    total = 0
    files = defaultdict(dict)
    with ProcessPoolExecutor(workers, mp_context=multiprocessing.get_context("spawn"), initializer=boot) as pool:
        for part, key, pin, count in pool.map(extract, ((out,spec,*t) for t in plan(root,parts))):
            require(key not in files[part], "Repeated batch")
            files[part][key] = pin
            total += count
            print(part,total,flush=True)
    require(total == (9518 if parts == ("cite",) else 8849), "Wrong panel size")
    return seal(out/"index.json", dict(spec=spec, files=files, frames=total))


def read(root, out, pin, part):
    require(pin and part in (*MAIN, "cite"), "Missing reference")
    ledger = json.loads(checked(out/"index.json",pin))
    require(json.loads(checked(out/"spec.json", ledger["spec"])) == identity(), "Protocol changed")
    files = dict(ledger["files"][part])
    for _,_,rows,offset in plan(root,[part]):
        key = block_id(part,rows,offset,ledger["spec"])
        file = path(out,part,key)
        sha = files.pop(key)
        require(file.with_suffix(".sha256").read_text()==sha, "Receipt changed")
        yield rows[offset]["group"], recover(file,sha,key,rows,offset)
    require(not files, "Unexpected batches")


if __name__ == "__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("root", type=Path)
    cli.add_argument("out", type=Path)
    cli.add_argument("--workers", type=int, default=6)
    cli.add_argument("--cite", action="store_true")
    args=cli.parse_args()
    print(run(args.root,args.out,("cite",) if args.cite else MAIN,args.workers),flush=True)

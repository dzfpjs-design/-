"""Build a training-only hard background supplement, separate from the existing photo evaluations."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re

import cv2
import numpy as np

from scripts import fire_matched as matched, fire_contrast_source as source
from scripts.fire_archive_clips import read
from scripts.fire_blind_infer import check, digest, freeze
from scripts.fire_blind_server import private_folder, publish
from scripts.fire_canopy_stills import SOURCES

META = "89301122a49ff13e784c40d8291a29602ed58612f9a2acfca7f983cd8eb806af"
MORE = {
    "外部烟羽/inputs": "e3892ae81eac56873a5205926358dee40e081384ca868fa3e9c24f4f20150761",
    "追加日期/dates": "6b33ece330d9c27f946853968f55bd2a7ba15b601f8d1483529e50f7d01e5524",
}


def station(camera):
    """Treat numeric tower, lens and PTZ variants as the same location across partners."""
    return re.sub(r"(?:[-_]\d+)+$", "", camera.casefold())


def permitted(row, blocked, days):
    return (
        row["shard"].startswith("train-")
        and station(row["camera"]) not in blocked
        and row["date"][:10] not in days
    )


def previous(root):
    old = {
        k: json.loads(read(root / (k + ".json"), h))
        for k, h in (SOURCES | MORE).items()
    }
    dates, paths = matched.old(root)
    stations = set()
    for name, rows in old.items():
        if name == "追加日期/dates":
            stations.update(station(x["view"].split("_", 1)[1]) for x in rows)
            continue
        for r in rows:
            if name == "火情原始标注/inputs":
                stations.add(station(r["site"]))
                dates.add(r["group"][:10])
            else:
                stations.add(station(r["view"]))
                dates.add(r["source_date"])
            path = root / Path(name).parent / r["file"]
            read(path, r.get("sha256", r.get("digest")))
            paths.add(path)
    check(len(dates) == 385 and len(stations) == 12)
    return dates, stations, paths


def groups(root, cache, wanted):
    for key, part in sorted({(x["shard"], x["part"]) for x in wanted}):
        file, buf = source.shard(cache, key)
        start, end = source.bounds(file.metadata, part)
        buf.fields.append((start, source.piece(cache, key, start, end)))
        tags = file.read_row_group(
            part, columns=source.COLUMNS, use_threads=False
        ).to_pylist()
        start, end = source.bounds(file.metadata, part, True)
        file_name = f"{key}.{start}-{end}.bin"
        dest = cache / "pieces" / file_name
        for sample in ("外部干扰", "同源复测"):
            path = root / sample / "pieces" / file_name
            if path.is_file() and not dest.exists():
                raw = read(path, path.with_suffix(".sha256").read_text())
                publish(dest, raw)
                publish(dest.with_suffix(".sha256"), sha256(raw).hexdigest().encode())
        images = source.images(cache, key, part)
        check(len(images) == len(tags))
        for ref in wanted:
            if (ref["shard"], ref["part"]) != (key, part):
                continue
            image, tag = images[ref["row"]], tags[ref["row"]]
            check(all(tag[k] == ref[k] for k in source.COLUMNS if k != "annotations"))
            check(not image["path"] or Path(image["path"]).name == ref["image_name"])
            boxes = matched.parse_boxes(tag["annotations"])
            check(bool(boxes) != ref["blank"])
            yield ref, boxes, image["bytes"]


def fingerprint(raw):
    pixels, _ = matched.pixels(raw)
    gray = cv2.imdecode(
        np.frombuffer(raw, np.uint8),
        cv2.IMREAD_GRAYSCALE | cv2.IMREAD_IGNORE_ORIENTATION,
    )
    small = cv2.resize(gray, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32)
    ac = cv2.dct(small)[:8, :8].flatten()[1:]
    bits = np.packbits(ac > np.median(ac)).tobytes()
    return sha256(raw).hexdigest(), pixels, int.from_bytes(bits, "big"), small


def repeated(sig, prior):
    key, pixel, bits, image = sig
    for original, decoded, hash_bits, thumb in prior:
        if key == original or pixel == decoded:
            return True
        if (bits ^ hash_bits).bit_count() <= 8 and np.abs(image - thumb).mean() <= 5:
            return True
    return False


def signature(path):
    return fingerprint(path.read_bytes())


def run(root, cache, out):
    cv2.setNumThreads(1)
    for directory in [cache, out, out / "frames"]:
        directory.mkdir(exist_ok=True, mode=0o700)
        private_folder(directory)
    dates, sites, paths = previous(root)
    meta = json.loads(read(root / "外部干扰/metadata.json", META))
    selected = [r for r in meta if permitted(r, sites, dates)]
    check(len(selected) == 308 and sum(r["blank"] for r in selected) == 105)
    matched.copy_ranges(root / "外部干扰", cache)
    plan = freeze(
        out / "plan.json",
        dict(
            code=sha256(Path(__file__).read_bytes()).hexdigest(),
            revision=source.REVISION,
            source=META,
            excluded=SOURCES | MORE,
            inputs=digest(selected),
            training_only=True,
            field_evidence=False,
            acceptance=False,
        ),
    )
    with ThreadPoolExecutor(4) as pool:
        prior = list(pool.map(signature, sorted(paths)))
    current = []
    kept = []
    excluded = Counter()
    seen = set()
    for record, boxes, raw in groups(root, cache, selected):
        idx = record["shard"], record["part"], record["row"]
        check(idx not in seen)
        seen.add(idx)
        # Single-target loss: never treat a second annotated plume as clear background.
        if len(boxes) > 1:
            excluded["multiple"] += 1
            continue
        sig = fingerprint(raw)
        if repeated(sig, prior):
            excluded["prior"] += 1
            continue
        if repeated(sig, current):
            excluded["internal"] += 1
            continue
        current.append(sig)
        path = out / "frames" / (sig[0] + ".jpg")
        if path.exists():
            read(path, sig[0])
        else:
            publish(path, raw)
        date = record["date"]
        when = datetime.strptime(date, matched.STAMP)
        kept.append(
            dict(
                digest=sig[0],
                decoded=sig[1],
                reference=idx,
                site=station(record["camera"]),
                day=date[:10],
                minute=when.hour * 60 + when.minute,
                box=boxes[0] if boxes else None,
            )
        )
    check(len(seen) == len(selected) == len(kept) + sum(excluded.values()))
    result = dict(
        plan=plan,
        prior=len(prior),
        excluded=dict(excluded),
        rows=sorted(kept, key=lambda x: x["digest"]),
    )
    print(len(kept), sum(r["box"] is None for r in kept), len(prior), dict(excluded))
    return freeze(out / "images.json", result)


if __name__ == "__main__":
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    for name in ("root", "cache", "out"):
        cli.add_argument(name, type=Path)
    print(run(**vars(cli.parse_args())))

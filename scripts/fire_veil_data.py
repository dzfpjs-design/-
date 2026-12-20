"""Recover registered pixel changes exclusively from already opened watch JPEGs."""

import argparse
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2
import numpy as np

from scripts import fire_veil as pixels
from scripts import fire_site_data as site
from scripts import fire_plume_residual as boundary
from scripts import fire_plume_context_fit as fit
from scripts import fire_plume_context_eval as replay
from scripts.fire_refine_data import references, code, read, seal, require, checked
from scripts.fire_feature_maps import store
from scripts.fire_refine_burden import INPUTS, COUNTS
from scripts.fire_refine_control import notify

WEIGHTS = "df012cb25d25b6f9b67513bf76c72bf04321068498ad61d3e8b3380d901d7394"
DEV = ("train", "valid", "timeline", "days", "additional")
WIDTH = 52


def proposals(values, model):
    if not values:
        return []
    return [
        boundary.apply(box, z) if boundary.compact(box) else box
        for box, z in zip(
            fit.positions(values), boundary.estimate(model, values), strict=True
        )
    ]


def split(root, encoded, site_dir, micro, archive, previous, name):
    if name in DEV:
        datasets = fit.report.datasets(root, encoded)
        if name == "additional":
            folder, rows = site_dir / "comparison", fit.report.extra(site_dir, datasets)
        else:
            folder, rows = datasets[name]
        scores = (
            fit.training(previous / "train", rows, archive)
            if name == "train"
            else fit.scores_for(name, rows, micro, archive)["monitor"]
        )
        pin = references(micro, "mps")[2][name]
        manifest = read(archive / "cache" / name, "features", pin)
        require(manifest["policy"] == site.version())
        for row, item in zip(rows, manifest["items"], strict=True):
            require(site.identity(row) == item["input"])
        meta = [
            (x["references"], x["methods"], bool(x["array"])) for x in manifest["items"]
        ]
        suffix = ".watch.jpg"
    else:
        require(name in COUNTS)
        base = archive / "controls"
        folder = base / name
        pin = read(base, "inputs", INPUTS)["parts"][name]
        rows = read(folder, "index", pin)["sequence"]
        peaks = read(previous / "peaks", "index", replay.PEAKS)["parts"][name]
        items = []
        for i, key in enumerate(peaks):
            items.extend(read(previous / "peaks" / name, str(i * 96), key))
        for row, item in zip(rows, items, strict=True):
            require(row["stamp"] == item["stamp"] and row["watch"] == item["watch"])
        meta = [(x["prior"], x["modes"], x["state"] == "ok") for x in items]
        scores = [x["scores"] for x in items]
        suffix = ".jpg"
    require(len(rows) == len(meta) == len(scores) == COUNTS.get(name, len(rows)))
    require(len({x["watch"] for x in rows}) == len(rows))
    return folder, suffix, rows, meta, scores


def sources(rows, meta, scores):
    refs = {}
    for batch in site.batches(rows):
        past = deque(maxlen=8)
        for i in batch:
            row = rows[i]
            now = row["stamp"]
            if past:
                stamp, k = past[-1]
                require(now > stamp)
                if now - stamp > 150 or rows[k]["size"] != row["size"]:
                    past.clear()
            clocks, methods, ok = meta[i]
            expected = site.history(past, now)
            require([t for t, _ in expected] == clocks and ok == bool(scores[i]))
            if ok:
                require(len(methods) == len(expected) == 3 and len(scores[i]) == 20)
            refs[i] = [k for _, k in expected] if ok else []
            past.append((now, i))
    return refs


def signature():
    return dict(
        code=code(
            "fire_veil",
            "fire_veil_data",
            "fire_plume_residual",
            "fire_site_data",
            "fire_fine_data",
        ),
        train=fit.TRAIN,
        control=replay.PEAKS,
        selection=replay.SELECTED,
        model=WEIGHTS,
        original=replay.PRIMARY,
        width=WIDTH,
    )


def extract(args, name, workers=6):
    root, encoded, site_dir, micro, archive, previous, output = args
    folder, suffix, rows, meta, scores = split(*args[:-1], name)
    state = read(previous, "residual", WEIGHTS)
    require(
        state["code"]
        == code("fire_plume_residual", "fire_plume_context_fit", "fire_plume_context")
    )
    refs = sources(rows, meta, scores)
    config = signature()
    # Commit to the ordered input, the original candidate source and extractor before resuming.
    dest = output / name
    seal(
        dest / "policy.json",
        dict(name=name, policy=config, rows=[site.identity(r) for r in rows]),
    )

    def block(start):
        stop = min(len(rows), start + 96)
        part = dest / (str(start) + ".f32")
        done = part.with_suffix(".done")
        if done.is_file():
            pin = done.read_text()
            load_part(part, pin, stop - start)
            return start, pin
        cache = {}

        def image(i):
            if i not in cache:
                row = rows[i]
                buf = checked(folder / (row["digest"] + suffix), row["watch"])
                cache[i] = pixels.decode(buf, row["size"])
            return cache[i]

        data = np.zeros((stop - start, 40, WIDTH), dtype="<f4")
        for i in range(start, stop):
            current = image(i)
            if refs[i]:
                points = proposals(scores[i], state["model"])
                data[i - start] = pixels.describe(
                    [current, *map(image, refs[i])], points, meta[i][1]
                )
            if len(cache) > 16:
                cache.clear()
        require(np.isfinite(data).all())
        pin = store(part, data.tobytes())
        notify(done, pin)
        print(name, stop, len(rows), flush=True)
        return start, pin

    with ThreadPoolExecutor(max_workers=workers) as pool:
        parts = [pin for _, pin in pool.map(block, range(0, len(rows), 96))]
    card = dict(
        policy=config, name=name, parts=parts, watches=[r["watch"] for r in rows]
    )
    print(name, "ready", seal(dest / "index.json", card), flush=True)


def load_part(path, pin, n):
    data = np.frombuffer(checked(path, pin), dtype="<f4").reshape(n, 40, WIDTH)
    require(np.isfinite(data).all())
    return data


def load(output, name, rows, pin):
    dest = output / name
    card = read(dest, "index", pin)
    require(
        card["policy"] == signature()
        and card["name"] == name
        and card["watches"] == [r["watch"] for r in rows]
    )
    return np.concatenate(
        [
            load_part(dest / (str(i) + ".f32"), key, min(len(rows) - i, 96))
            for i, key in zip(range(0, len(rows), 96), card["parts"], strict=True)
        ]
    )


def paths(parser):
    for field in (
        "root",
        "encoded",
        "site_dir",
        "micro",
        "archive",
        "previous",
        "output",
    ):
        parser.add_argument(field, type=Path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    paths(parser)
    parser.add_argument("names", nargs="+", choices=(*DEV, *COUNTS))
    options = parser.parse_args()
    names = vars(options).pop("names")
    cv2.setNumThreads(1)
    for part in names:
        extract(tuple(vars(options).values()), part)

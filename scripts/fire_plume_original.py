"""Paired development replay from original JPEGs and their archived gateway views."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import monotonic

import cv2
import numpy as np
import torch

from scripts import fire_plume_quality_replay as frozen
from scripts.fire_bench import _read
from scripts.fire_codec_baseline import ARCHIVE
from scripts.fire_codec_pairs import source
from scripts.fire_codec_train import calibrate
from scripts.fire_plume_quality_assess import MODEL
from scripts.fire_refine_data import checked, code, read, require, seal
from scripts.fire_site_external import INPUT, unique

data = frozen.data
site = data.site
ARMS = ("watch", "original", "watch2", "original2")
GROUPS = ("valid", "timeline", "additional", "days")
BATCH = 8
STEP = 96


def policy():
    return dict(
        model=MODEL,
        detector=frozen.policy(MODEL),
        scripts=code(
            "fire_plume_original",
            "fire_codec_train",
            "fire_codec_pairs",
            "fire_site_external",
            "fire_site_data",
            "fire_veil_data",
        ),
        groups=list(GROUPS),
        arms=list(ARMS),
        batch=BATCH,
        step=STEP,
        eligibility="registered",
        device="mps",
        torch=str(torch.__version__),
        cv=cv2.__version__,
        acceptance=False,
        field_evidence=False,
    )


def originals(root, site_dir, name, rows):
    require(name in GROUPS)
    if name == "days":
        folder = root / "连续视频/网关逐帧复核/stills"
        plan = read(folder, "plan", read(folder, "sealed", ARCHIVE)["plan"])
        originals = [
            dict(file=f, digest=k, stamp=int(Path(f).stem), size=[1536, 1024])
            for f, k in plan["images"]
            if f.startswith("连续值守对照/")
        ]
        originals.sort(key=lambda r: r["stamp"])
        require(
            len(originals) == 2880
            and [r["stamp"] for r in originals] == [r["stamp"] for r in rows]
        )
        base = root
    elif name == "additional":
        base = site_dir / "高频对照"
        originals = list(unique(read(base, "inputs", INPUT)))
        require(
            len(originals) == 111
            and [r["group"] for r in originals] == [r["group"] for r in rows]
        )
    else:
        base = root / "样本库"
        originals = source(root)[name]
        data.fit.aligned(rows, originals)
    require([r["digest"] for r in originals] == [r["digest"] for r in rows])
    return base.resolve(), [
        {k: r[k] for k in ("file", "digest", "size")} for r in originals
    ]


def decode(raw, size):
    arr = cv2.imdecode(
        np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION
    )
    require(arr is not None and list(arr.shape[1::-1]) == size)
    return arr


def resize(arr, scale):
    w, h = site.W * scale, site.H * scale
    interpolation = (
        cv2.INTER_AREA if w <= arr.shape[1] and h <= arr.shape[0] else cv2.INTER_LINEAR
    )
    bgr = cv2.resize(arr, (w, h), interpolation=interpolation)
    return cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY), cv2.addWeighted(
        bgr[:, :, 0], 1.0, bgr[:, :, 2], -1.0, 128.0
    )


def align(now, past):
    # Estimate motion once on the historical watch path for all four arms.
    for mode, operation in (
        ("corners", site.align_map),
        ("stationary", site.stationary),
        ("tiles", site.anchored),
    ):
        transform = operation(now, past)
        if transform is not None:
            require(
                np.array_equal(transform[:, :2], np.eye(2))
                and np.isfinite(transform).all()
            )
            return mode, transform
    raise ValueError("Previously registered frame no longer registers")


def features(now, past, transforms, scale):
    y, color = now
    require(
        scale in (1, 2)
        and len(past) == len(transforms) == 3
        and y.shape == (site.H * scale, site.W * scale)
    )
    signals = [y, color, site.delta(y, cv2.blur(y, (11, 11)), 4.0), site.detail(y)]
    for prior, matrix in zip(past, transforms, strict=True):
        require(prior.shape == y.shape)
        shift = matrix.copy()
        shift[:, 2] *= scale
        old = cv2.warpAffine(
            prior, shift, y.shape[::-1], borderMode=cv2.BORDER_REFLECT_101
        )
        signals.append(site.normalize(y, old))
    signals.append(site.delta(signals[3], site.detail(old), 12.0))
    return np.dstack(signals)


def inputs(args, name):
    root, _, site_dir, micro, archive, *_ = args
    folder, suffix, rows, meta, scores = data.split(*args[:6], name)
    refs = data.sources(rows, meta, scores)
    base, files = originals(root, site_dir, name, rows)
    pin = data.references(micro, "mps")[2][name]
    items = read(archive / "cache" / name, "features", pin)["items"]

    def frame(i):
        r = rows[i]
        watch = decode(checked(folder / (r["digest"] + suffix), r["watch"]), r["size"])
        src = files[i]
        original = decode(
            _read(base, dict(file=src["file"], sha256=r["digest"])), src["size"]
        )
        views = [resize(a, s) for s in (1, 2) for a in (watch, original)]
        return cv2.pyrDown(views[0][0]), views

    def prepare(i, cache):
        now, views = cache[i]
        history = [cache[k] for k in refs[i]]
        methods, transforms = zip(
            *(align(now, prev[0]) for prev in history), strict=True
        )
        require(list(methods) == meta[i][1])
        bundle = [
            features(view, [past[j][0] for _, past in history], transforms, 1 + j // 2)
            for j, view in enumerate(views)
        ]
        require(site.checksum(bundle[0].tobytes()) == items[i]["array"])
        return bundle

    identity = [
        dict(
            **site.identity(r),
            original=r["digest"],
            size_original=f["size"],
            state=frozen.reason(m),
        )
        for r, f, m in zip(rows, files, meta, strict=True)
    ]
    return identity, refs, frame, prepare


def validate(rows, predictions):
    for row, points in zip(rows, predictions, strict=True):
        if row["state"] != "ok":
            require(points is None)
            continue
        require(isinstance(points, dict) and set(points) == set(ARMS))
        for p in points.values():
            x, y, a, b = p["box"]
            require(0 <= x < a <= 1 and 0 <= y < b <= 1 and 0 <= p["score"] <= 1)


def infer(net, pool, frame, prepare, refs, start, stop):
    result = [None] * (stop - start)
    cache = {}
    for k in range(start, stop, BATCH):
        indices = [j for j in range(k, min(k + BATCH, stop)) if refs[j]]
        if not indices:
            continue
        needed = set(indices).union(*(refs[i] for i in indices))
        missing = sorted(needed - cache.keys())
        cache = {j: cache[j] for j in needed if j in cache}
        cache.update(zip(missing, pool.map(frame, missing), strict=True))
        batch = list(pool.map(lambda j: prepare(j, cache), indices))
        for j, arm in enumerate(ARMS):
            out = frozen.detector.forecast(
                net, [b[j] for b in batch], [True] * len(batch), "mps"
            )
            for i, p in zip(indices, out, strict=True):
                if result[i - start] is None:
                    result[i - start] = {}
                result[i - start][arm] = p["quality"][0]
    return result


def block(folder, start, key, rows, pin):
    part = read(folder, str(start), pin)
    require(part["key"] == key and part["start"] == start)
    validate(rows[start : start + STEP], part["predictions"])
    return part["predictions"]


def group(args, name, net, protocol, thresholds):
    folder = args[-1] / "paired" / name
    rows, refs, frame, prepare = inputs(args, name)
    key = seal(
        folder / "inputs.json",
        dict(name=name, protocol=protocol, thresholds=thresholds, rows=rows),
    )
    parts = []
    predictions = []
    started = monotonic()
    with ThreadPoolExecutor(6) as pool:
        for start in range(0, len(rows), STEP):
            marker = folder / f"{start}.done"
            stop = min(start + STEP, len(rows))
            if marker.exists():
                pin = marker.read_text()
            else:
                values = infer(net, pool, frame, prepare, refs, start, stop)
                validate(rows[start:stop], values)
                pin = seal(
                    folder / f"{start}.json",
                    dict(start=start, key=key, predictions=values),
                )
                data.notify(marker, pin)
            predictions.extend(block(folder, start, key, rows, pin))
            parts.append(pin)
            print(name, stop, round(monotonic() - started, 2), flush=True)
    return seal(folder / "index.json", dict(key=key, parts=parts)), predictions


def thresholds(root, predictions):
    rows = source(root)["valid"]
    cuts = {}
    for arm in ARMS:
        guesses = [
            dict(state="ok", **p[arm]) if p else dict(state="unavailable")
            for p in predictions
        ]
        cuts[arm] = calibrate(rows, guesses)
        require(cuts[arm]["negative"] == 151)
    return cuts


def run(args):
    cv2.setNumThreads(1)
    torch.set_num_threads(3)
    net, old = frozen.train.restore(args[-2], MODEL)
    net.to("mps")
    out = args[-1] / "paired"
    protocol = seal(out / "protocol.json", policy())
    pins = {}
    pins["valid"], valid = group(args, "valid", net, protocol, None)
    cuts = thresholds(args[0], valid)
    require(abs(cuts["watch"]["limit"] - old["quality"]["temporal"]["limit"]) <= 1e-5)
    locked = seal(
        out / "cutoffs.json", dict(protocol=protocol, valid=pins["valid"], cuts=cuts)
    )
    for name in GROUPS[1:]:
        pins[name], _ = group(args, name, net, protocol, locked)
    return seal(
        out / "index.json", dict(protocol=protocol, thresholds=locked, groups=pins)
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    data.paths(parser)
    parser.add_argument("dest", type=Path)
    print(run(tuple(vars(parser.parse_args()).values())))

"""Local brightening as an offline search point only. No boxes or alarms are generated."""

import argparse
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2
import numpy as np

from scripts import fire_plume_original as pairs
from scripts import fire_plume_short_history as ordered
from scripts.fire_refine_data import read, seal, require, code, checksum, checked
from scripts.fire_codec_train import earliest
from scripts.fire_refine_control import notify

site = pairs.site
ext = ordered.ext
PAIRS = "6a91fd964b23d8cf40b3ac60335ef4d83a0692db9858c12b0bd315d35836b361"
ORDERED = "38d17010c2f13cdd697a2bfc3d6ee1d3c4bac2c870357d1165ad30dcb3ecdd9f"


def point(y, old):
    """Estimate a local change relative to surrounding light and historical variation."""
    require(
        y.shape == (site.H, site.W)
        and len(old) == 3
        and all(a.shape == y.shape for a in old)
    )
    a, b, c = [cv2.blur(x, (3, 3)).astype(np.float32) for x in old]
    lo = np.minimum(np.minimum(a, b), c)
    hi = np.maximum(np.maximum(a, b), c)
    center = a + b + c - lo - hi
    diff = cv2.blur(y, (3, 3)).astype(np.float32) - center
    change = diff - cv2.blur(diff, (81, 81))
    # Clip isolated pixels before averaging. High past variation reduces the vote.
    response = np.clip(change / (4.0 + hi - lo), -4.0, 4.0)
    values = cv2.blur(response, (13, 13))
    margin = 16
    _, score, _, (x, z) = cv2.minMaxLoc(values[margin:-margin, margin:-margin])
    return dict(
        score=score, x=(x + margin + 0.5) / site.W, y=(z + margin + 0.5) / site.H
    )


def infer(current, history):
    y, small = current
    aligned = []
    for old, prev in history:
        matrix = site.align_map(small, prev)
        if matrix is None:
            matrix = site.stationary(small, prev)
        if matrix is None:
            matrix = site.anchored(small, prev)
        if matrix is None:
            return None
        aligned.append(
            cv2.warpAffine(
                old, matrix, (site.W, site.H), borderMode=cv2.BORDER_REFLECT_101
            )
        )
    return point(y, aligned)


def freeze(folder, plan, items, pool):
    """Three ordered references, with a separate in-memory window for each sequence."""
    cache = deque(maxlen=8)
    chunk = []
    pins = []

    def save():
        start = len(pins) * pairs.STEP
        marker = folder / f"{start}.done"
        identity = [v[0] for v in chunk]
        if not marker.exists():

            def locate(item):
                info, now, prior = item
                result = infer(now, prior) if prior else None
                require(bool(result) == (info["state"] == "ok"))
                return result

            out = list(pool.map(locate, chunk))
            key = seal(
                folder / f"{start}.json",
                dict(start=start, policy=plan, rows=identity, values=out),
            )
            notify(marker, key)
        key = marker.read_text()
        saved = read(folder, str(start), key)
        require(
            saved["start"] == start
            and saved["policy"] == plan
            and saved["rows"] == identity
        )
        require(len(saved["values"]) == len(identity))
        pins.append(key)
        chunk.clear()

    for info, payload in items:
        if info["reset"]:
            cache.clear()
        if info["state"] == "repeat":
            chunk.append((info, None, []))
        else:
            current = site.geometry(payload, info["size"])[:2]
            past = dict(cache)
            refs = [past[i] for i in info["refs"]]
            cache.append((info["frame"], current))
            chunk.append((info, current, refs))
        if len(chunk) == pairs.STEP:
            save()
    if chunk:
        save()
    require(pins)
    return seal(folder / "index.json", dict(parts=pins, plan=plan))


def restore(folder, plan, pin):
    index = read(folder, "index", pin)
    require(index["plan"] == plan)
    result = []
    for i, key in enumerate(index["parts"]):
        record = read(folder, str(i * pairs.STEP), key)
        require(record["start"] == len(result) and record["policy"] == plan)
        for row, v in zip(record["rows"], record["values"], strict=True):
            require(bool(v) == (row["state"] == "ok"))
            if v:
                require(
                    -4.001 <= v["score"] <= 4.001 and 0 < v["x"] < 1 and 0 < v["y"] < 1
                )
            result.append((row, v))
    return result


def watch(args, name):
    folder, suffix, rows, meta, prior = pairs.data.split(*args[:6], name)
    refs = pairs.data.sources(rows, meta, prior)
    base = args[-1] / "paired"
    index = read(base, "index", PAIRS)
    info = read(base / name, "index", index["groups"][name])
    known = read(base / name, "inputs", info["key"])["rows"]
    require(len(known) == len(rows))
    for group in site.batches(rows):
        for k, i in enumerate(group):
            row = rows[i]
            state = pairs.frozen.reason(meta[i])
            require(known[i]["watch"] == row["watch"] and known[i]["state"] == state)
            payload = checked(folder / (row["digest"] + suffix), row["watch"])
            yield (
                dict(
                    frame=i,
                    reset=k == 0,
                    state=state,
                    refs=refs[i],
                    size=row["size"],
                    jpeg=row["watch"],
                ),
                payload,
            )


def sequence(out, group, photos):
    index = read(out / "ordered", "report", ORDERED)["predictions"]
    lock = read(out / "ordered", "predictions", index)
    rows = ordered.restore(out / "ordered" / group, lock["policy"], lock["pins"][group])
    for i, (row, (n, t, raw, size)) in enumerate(zip(rows, photos, strict=True)):
        require(
            (row["frame"], row["jpeg"], row["media"], row["size"])
            == (n, checksum(raw), t, size)
        )
        yield (
            dict(
                frame=n,
                reset=not i,
                state=row["state"],
                refs=row["prior"],
                size=size,
                jpeg=row["jpeg"],
            ),
            raw,
        )


def watches(rows, values):
    indices = [r["frame"] for r, p in values]
    require(sorted(indices) == list(range(len(rows))))
    lookup = dict(zip(indices, [p for r, p in values], strict=True))
    return [lookup[i] for i in range(len(rows))]


def calibrate(labels, points):
    zero = earliest(labels)
    scores = [
        p["score"]
        for r, p in zip(labels, points, strict=True)
        if p and r["stamp"] <= zero[r["event"]] - 300
    ]
    require(len(scores) == 151)
    return max(scores)


def summarize(items, cut):
    return dict(
        frames=len(items),
        available=sum(p is not None for p in items),
        above=sum(1 for p in items if p and p["score"] > cut),
    )


def window(entries, cut):
    result = summarize([p for _, p in entries], cut)
    raw = []
    for row, p in entries:
        if p and row["box"]:
            x, y, u, v = row["box"]
            if x <= p["x"] < u and y <= p["y"] < v:
                raw.append((row, p))
    kept = [r for r, p in raw if p["score"] > cut]
    return dict(
        **result,
        marked=sum(bool(r["box"]) for r, p in entries),
        raw=len(raw),
        located=len(kept),
        raw_events=len({r["event"] for r, p in raw}),
        events=len({r["event"] for r in kept}),
    )


def segment(base, name, rows, cut):
    hits = []
    shown = []
    noise = 0
    marked = []
    for (r, p), (i, photo, bmp) in zip(rows, ext.fesb.archive(base, name), strict=True):
        require(r["frame"] == i and r["jpeg"] == checksum(photo))
        mask = ext.fesb.truth(bmp)
        if mask.any():
            marked.append(i)
        if p and mask[int(p["y"] * mask.shape[0]), int(p["x"] * mask.shape[1])]:
            hits.append(i)
            if p["score"] > cut:
                shown.append(i)
        if p and p["score"] > cut and not mask.any():
            noise += 1
    return dict(
        **summarize([p for r, p in rows], cut),
        marked=len(marked),
        raw=len(hits),
        located=len(shown),
        first=hits[0] if hits else None,
        first_shown=shown[0] if shown else None,
        first_marked=marked[0] if marked else None,
        noise=noise,
    )


def run(args):
    cv2.setNumThreads(1)
    root = args[0]
    out = args[-1]
    folder = out / "change"
    base = root / "事故核对/候选次源"
    video = root / "连续视频/FIRESENSE"
    meta = read(video, "manifest", ext.video.MANIFEST)
    plan = seal(
        folder / "policy.json",
        dict(
            paired=PAIRS,
            ordered=ORDERED,
            acceptance=False,
            field_evidence=False,
            code=code(
                "fire_plume_change_point",
                "fire_plume_original",
                "fire_site_data",
                "fire_plume_short_history",
                "fire_plume_external",
            ),
            cv=cv2.__version__,
        ),
    )
    labels = pairs.source(root)
    pins = {}
    with ThreadPoolExecutor(6) as pool:

        def process(name, items):
            pins[name] = freeze(folder / name, plan, items, pool)
            print(name[:12], flush=True)

        process("valid", watch(args, "valid"))
        valid = watches(labels["valid"], restore(folder / "valid", plan, pins["valid"]))
        cut = calibrate(labels["valid"], valid)
        lock = seal(
            folder / "threshold.json", dict(plan=plan, valid=pins["valid"], cut=cut)
        )
        for name in ("timeline", "days"):
            process(name, watch(args, name))
        for g in ext.fesb.ARCHIVES:
            process(g, sequence(out, g, ext.photographs(base, g)))
        for m in meta:
            g = m["sha256"]
            process(g, sequence(out, g, ext.pictures(video, m)))
    pin = seal(folder / "index.json", dict(policy=plan, pins=pins, threshold=lock))
    data = {k: restore(folder / k, plan, v) for k, v in pins.items()}
    timeline = labels["timeline"]
    zero = earliest(timeline)
    whole = list(zip(timeline, watches(timeline, data["timeline"]), strict=True))
    early = [(r, p) for r, p in whole if 0 <= r["stamp"] - zero[r["event"]] < 60]
    inclusive = [(r, p) for r, p in whole if 0 <= r["stamp"] - zero[r["event"]] <= 60]
    masks = {k: segment(base, k, data[k], cut) for k in ext.fesb.ARCHIVES}
    movies = {
        m["file"]: summarize([p for r, p in data[m["sha256"]]], cut) for m in meta
    }
    return seal(
        folder / "report.json",
        dict(
            predictions=pin,
            cut=cut,
            timeline=window(whole, cut),
            early=window(early, cut),
            inclusive=window(inclusive, cut),
            days=summarize([p for r, p in data["days"]], cut),
            fesb=masks,
            firesense=movies,
        ),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    pairs.data.paths(parser)
    parser.add_argument("dest", type=Path)
    print(run(tuple(vars(parser.parse_args()).values())))

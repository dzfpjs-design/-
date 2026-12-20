"""Recover only previously unregistered frames. No access to live cameras or workspace state."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2
import torch

from scripts import fire_plume_registration as align
from scripts import fire_plume_short_history as short
from scripts import fire_plume_quality_replay as legacy
from scripts.fire_plume_quality_assess import MODEL
from scripts.fire_refine_data import read, seal, checksum, checked, require, code
from scripts.fire_refine_control import notify

ORDERED = "38d17010c2f13cdd697a2bfc3d6ee1d3c4bac2c870357d1165ad30dcb3ecdd9f"
PREDICTIONS = "1493fe7bfacfb97c81ae024982b5baaa8c4c5682daa3c365c5d56ec6a8383ad4"
GROUPS = ("timeline", "days", "additional", *legacy.data.COUNTS)
STEP = 64


def policy(cut):
    return dict(
        scripts=code(
            "fire_plume_registration",
            "fire_plume_recover",
            "fire_plume_short_history",
            "fire_plume_external",
            "fire_veil_data",
            "fire_site_data",
        ),
        model=MODEL,
        primary=legacy.policy(MODEL),
        predictions=PREDICTIONS,
        ordered=ORDERED,
        device="mps",
        step=STEP,
        cv=cv2.__version__,
        torch=str(torch.__version__),
        cut=cut,
        field_evidence=False,
        acceptance=False,
    )


def watch(args, name):
    require(name in GROUPS)
    folder, suffix, rows, meta, scores = legacy.data.split(*args[:6], name)
    legacy.data.sources(rows, meta, scores)
    clock = {(r["group"], r["stamp"]): i for i, r in enumerate(rows)}
    require(len(clock) == len(rows))
    ledger = []
    for row, info in zip(rows, meta, strict=True):
        refs = [clock[(row["group"], t)] for t in info[0]]
        ledger.append(
            dict(
                key=row["watch"],
                size=row["size"],
                source=row["group"],
                time=row["stamp"],
                refs=refs,
                state=legacy.reason(info),
            )
        )

    def payload(i):
        r = rows[i]
        return checked(folder / (r["digest"] + suffix), r["watch"])

    return ledger, payload


def clips(args):
    folder = args[0] / "连续视频/FIRESENSE"
    old = args[-2] / "ordered"
    index = read(old, "predictions", read(old, "report", ORDERED)["predictions"])
    for m in read(folder, "manifest", short.ext.video.MANIFEST):
        name = m["sha256"]
        rows = short.restore(old / name, index["policy"], index["pins"][name])
        photos = list(short.ext.pictures(folder, m))
        require(
            list(short.history(photos))
            == [
                {
                    k: r[k] if k != "state" or not r["prior"] else "pending"
                    for k in ("frame", "media", "jpeg", "size", "prior", "state")
                }
                for r in rows
            ]
        )
        by_frame = {r["frame"]: j for j, r in enumerate(rows)}
        ledger = [
            dict(
                key=r["jpeg"],
                size=r["size"],
                source=name,
                time=r["media"],
                refs=[by_frame[f] for f in r["prior"]],
                state=r["state"],
            )
            for r in rows
        ]
        yield name, ledger, lambda i, photos=photos: photos[i][2]


def validate(ledger, i):
    r = ledger[i]
    require(r["state"] in ("ok", "alignment", "history", "repeat"))
    indices = r["refs"]
    if r["state"] in ("history", "repeat"):
        require(not indices)
        return
    require(
        len(indices) == 3
        and all(type(j) is int and 0 <= j < len(ledger) for j in indices)
    )
    refs = [ledger[j] for j in indices]
    require(all(v["source"] == r["source"] and v["size"] == r["size"] for v in refs))
    require(len({v["key"] for v in [r, *refs]}) == 4)
    require(
        r["time"]
        > refs[0]["time"]
        > refs[1]["time"]
        > refs[2]["time"]
        >= r["time"] - 420
    )


def predict(ledger, indices, raw, pool, net):
    def decode(i):
        payload = raw(i)
        require(checksum(payload) == ledger[i]["key"])
        return align.site.geometry(payload, ledger[i]["size"])

    out = []
    for start in range(0, len(indices), 8):
        subset = indices[start : start + 8]
        needed = sorted(set(subset).union(*(ledger[i]["refs"] for i in subset)))
        images = dict(zip(needed, pool.map(decode, needed), strict=True))

        def frame(i):
            now = images[i]
            prev = [images[j][:2] for j in ledger[i]["refs"]]
            # Distinct compressed representations of identical pixels are not history.
            pixels = [checksum(v[0].tobytes()) for v in [now, *prev]]
            if len(set(pixels)) < 4:
                return dict(state="duplicate", modes=[]), None, None
            return align.recover(now, prev)

        recovered = list(pool.map(frame, subset))
        accepted = [v for _, v, _ in recovered if v is not None]
        detections = iter(
            legacy.detector.forecast(net, accepted, [True] * len(accepted), "mps")
        )
        for i, (record, image, valid) in zip(subset, recovered, strict=True):
            if image is not None:
                point = next(detections)["quality"][0]
                record.update(point=point, visible=align.visible(valid, point["box"]))
            out.append(dict(index=i, **record))
        require(next(detections, None) is None)
    return out


def verify(values, indices):
    require([v["index"] for v in values] == list(indices))
    for v in values:
        modes = v["modes"]
        if v["state"] == "recovered":
            require(
                len(modes) == 3
                and set(modes) <= {"stable", "translation", "similarity"}
            )
            require(type(v["visible"]) is bool and 0 < v["coverage"] <= 1)
            p = v["point"]
            x, y, u, w = p["box"]
            require(0 <= x < u <= 1 and 0 <= y < w <= 1 and 0 <= p["score"] <= 1)
        else:
            require("point" not in v and "visible" not in v)
            if v["state"] == "duplicate":
                require(not modes)
            else:
                require(
                    v["state"] == "rejected"
                    and 1 <= len(modes) <= 3
                    and modes[-1]
                    in (
                        "texture",
                        "tracks",
                        "motion",
                        "consensus",
                        "spread",
                        "extent",
                        "background",
                    )
                )


def blocks(ledger):
    for i in range(len(ledger)):
        validate(ledger, i)
    missing = [i for i, r in enumerate(ledger) if r["state"] == "alignment"]
    return [missing[k : k + STEP] for k in range(0, len(missing), STEP)]


def process(folder, name, plan, ledger, raw, pool, net):
    key = seal(folder / "inputs.json", dict(plan=plan, ledger=ledger, name=name))
    pins = []
    batches = blocks(ledger)
    for n, ids in enumerate(batches):
        marker = folder / f"{n}.done"
        if not marker.exists():
            values = predict(ledger, ids, raw, pool, net)
            verify(values, ids)
            notify(
                marker,
                seal(folder / f"{n}.json", dict(inputs=key, batch=n, values=values)),
            )
        pin = marker.read_text()
        packet = read(folder, str(n), pin)
        require(packet["inputs"] == key and packet["batch"] == n)
        verify(packet["values"], ids)
        pins.append(pin)
    print(name[:10], sum(map(len, batches)), flush=True)
    return seal(folder / "index.json", dict(inputs=key, parts=pins))


def restore(folder, name, plan, pin):
    saved = read(folder, "index", pin)
    identity = read(folder, "inputs", saved["inputs"])
    require(identity["plan"] == plan and identity["name"] == name)
    ledger = identity["ledger"]
    records = [None] * len(ledger)
    for n, (ids, digest) in enumerate(zip(blocks(ledger), saved["parts"], strict=True)):
        packet = read(folder, str(n), digest)
        require(packet["inputs"] == saved["inputs"] and packet["batch"] == n)
        verify(packet["values"], ids)
        for item in packet["values"]:
            records[item["index"]] = item
    return ledger, records


def run(args):
    cv2.setNumThreads(1)
    torch.set_num_threads(2)
    net, cuts = legacy.train.restore(args[-3], MODEL)
    net.to("mps")
    out = args[-1] / "replay"
    key = seal(out / "policy.json", policy(cuts["quality"]["temporal"]["limit"]))
    result = {}
    with ThreadPoolExecutor(6) as pool:
        for name, ledger, raw in clips(args):
            result[name] = process(out / name, name, key, ledger, raw, pool, net)
        require(len(result) == 22)
        for name in GROUPS:
            ledger, raw = watch(args, name)
            result[name] = process(out / name, name, key, ledger, raw, pool, net)
    return seal(out / "index.json", dict(policy=key, groups=result))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    legacy.data.paths(parser)
    parser.add_argument("ordered", type=Path)
    parser.add_argument("dest", type=Path)
    print(run(tuple(vars(parser.parse_args()).values())))

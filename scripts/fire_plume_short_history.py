"""Offline short-history transfer probe on two open continuous sources."""

import argparse
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2
import torch

from scripts import fire_plume_external as ext
from scripts import fire_site_data as site
from scripts.fire_bench import PRIMARY, SECONDARY
from scripts.fire_fesb_crops import BASELINE
from scripts.fire_plume_stream_pair import REPORT
from scripts.fire_refine_control import notify
from scripts.fire_refine_data import read, seal, code, require, checksum
from scripts.fire_site_report import eligible

STEP = 48


def history(frames):
    """Never reinterpret unknown archive frame times as seconds."""
    prior = deque(maxlen=8)
    last = None
    for frame, t, raw, size in frames:
        if last:
            n, previous, old = last
            require(frame > n and (previous is None) == (t is None))
            if t is None:
                require(frame == n + 1)
            else:
                require(t > previous)
            if size != old or (t is not None and t - previous > 1.0):
                prior.clear()
        last = (frame, t, size)
        key = checksum(raw)
        refs = []
        if any(key == r[1] for r in prior):
            state = "repeat"
        else:
            # The same ordered slots as site.history. Prune time gaps above.
            if len(prior) >= 3:
                refs = [prior[-1], prior[-(len(prior) // 2 + 1)], prior[0]]
            state = "pending" if refs else "history"
            prior.append((frame, key))
        yield dict(
            frame=frame,
            jpeg=key,
            media=t,
            size=size,
            prior=[r[0] for r in refs],
            state=state,
        )


def prepare(rows, photos, net, pool):
    by_frame = {n: (raw, size) for n, _, raw, size in photos}
    needed = set()
    for r in rows:
        if r["prior"]:
            needed.update([r["frame"], *r["prior"]])
    ids = sorted(needed)
    decoded = dict(
        zip(ids, pool.map(lambda n: site.geometry(*by_frame[n]), ids), strict=True)
    )

    def compute(row):
        previous = [decoded[k][:2] for k in row["prior"]]
        return site.features(decoded[row["frame"]], previous)[0] if previous else None

    output = []
    for i in range(0, len(rows), 8):
        group = rows[i : i + 8]
        frames = list(pool.map(compute, group))
        usable = [v for v in frames if v is not None]
        preds = iter(ext.detector.forecast(net, usable, [True] * len(usable), "mps"))
        for r, x in zip(group, frames, strict=True):
            point = next(preds)["quality"][0] if x is not None else None
            output.append(
                dict(
                    state="ok"
                    if point
                    else ("alignment" if r["prior"] else r["state"]),
                    point=point,
                )
            )
        require(next(preds, None) is None)
    return output


def validate(row, value):
    if not row["prior"]:
        require(value == dict(state=row["state"], point=None))
    elif value["state"] == "alignment":
        require(value["point"] is None)
    else:
        p = value["point"]
        require(value["state"] == "ok" and p and 0 <= p["score"] <= 1)
        x, y, w, h = p["box"]
        require(0 <= x < w <= 1 and 0 <= y < h <= 1)


def record(folder, plan, photos, verified, net, pool):
    photos = list(photos)
    rows = list(history(photos))
    for r, v in zip(rows, verified, strict=True):
        require(all(r[k] == v[k] for k in ("frame", "media", "jpeg")))
    identity = seal(folder / "inputs.json", dict(policy=plan, inputs=rows))
    pins = []
    for i in range(0, len(rows), STEP):
        key = folder / f"{i}.done"
        part = rows[i : i + STEP]
        if not key.exists():
            items = prepare(part, photos, net, pool)
            for r, v in zip(part, items, strict=True):
                validate(r, v)
            pin = seal(
                folder / f"{i}.json", dict(identity=identity, start=i, outputs=items)
            )
            notify(key, pin)
        pins.append(key.read_text())
    return seal(folder / "index.json", dict(inputs=identity, parts=pins))


def restore(folder, plan, pin):
    index = read(folder, "index", pin)
    inputs = read(folder, "inputs", index["inputs"])
    require(inputs["policy"] == plan)
    rows = inputs["inputs"]
    out = []
    for i, key in zip(range(0, len(rows), STEP), index["parts"], strict=True):
        piece = read(folder, str(i), key)
        require(piece["identity"] == index["inputs"] and piece["start"] == i)
        for r, v in zip(rows[i : i + STEP], piece["outputs"], strict=True):
            validate(r, v)
            out.append(dict(r, **v))
    return out


def indicated(row, cut=None):
    point = row["point"]
    if point and (cut is None or eligible(point["score"], cut)):
        return ext.focus.compact(point["box"])


def summary(rows, cut):
    shown = [v for v in rows if indicated(v, cut)]
    states = {
        state: sum(r["state"] == state for r in rows)
        for state in ("ok", "history", "alignment", "repeat")
    }
    require(sum(states.values()) == len(rows))
    return dict(
        states=states,
        frames=len(rows),
        hints=len(shown),
        first=shown[0]["frame"] if shown else None,
    )


def segmentation(source, name, rows, primary, cut):
    result = summary(rows, cut)
    truth, raw, found, before, extra, unmarked = [], [], [], [], [], []
    for row, p, (n, photo, bmp) in zip(
        rows, primary, ext.fesb.archive(source, name), strict=True
    ):
        require(
            n == row["frame"] == p["frame"]
            and row["jpeg"] == p["jpeg"] == checksum(photo)
            and p["bmp"] == checksum(bmp)
        )
        mask = ext.fesb.truth(bmp)
        if mask.any():
            truth.append(n)
        score, box = p["primary"]
        if score >= 0.5 and ext.fesb.locate(mask, score, box)["center"]:
            before.append(n)
        point = indicated(row)
        if point and ext.fesb.locate(mask, row["point"]["score"], point)["center"]:
            raw.append(n)
            if indicated(row, cut):
                found.append(n)
                if score < 0.5:
                    extra.append(n)
        if not mask.any() and indicated(row, cut):
            unmarked.append(n)
    return dict(
        **result,
        marked=len(truth),
        first_marked=truth[0] if truth else None,
        raw=len(raw),
        primary=len(before),
        located=len(found),
        first_located=found[0] if found else None,
        first_primary=before[0] if before else None,
        extra=len(extra),
        on_unmarked=len(unmarked),
    )


def run(model, base, source, clips, out):
    cv2.setNumThreads(1)
    torch.set_num_threads(2)
    net, cuts = ext.fit.restore(model, ext.MODEL)
    net.to("mps")
    cut = cuts["quality"]["temporal"]["limit"]
    original = out / "external"
    dest = out / "ordered"
    pin = read(original, "report", REPORT)["predictions"]
    selection = read(original, "predictions", pin)["plan"]
    verified = ext.restore_predictions(original, selection, pin)
    meta = read(clips, "manifest", ext.video.MANIFEST)
    plan = seal(
        dest / "policy.json",
        dict(
            acceptance=False,
            field_evidence=False,
            report=REPORT,
            model=ext.MODEL,
            threshold=cut,
            primary=BASELINE,
            step=STEP,
            torch=str(torch.__version__),
            cv2=cv2.__version__,
            scripts=code(
                "fire_plume_short_history",
                "fire_plume_external",
                "fire_site_data",
                "fire_site_report",
            ),
            focus=checksum(Path(ext.focus.__file__).read_bytes()),
        ),
    )
    groups = [(name, ext.photographs(source, name)) for name in ext.fesb.ARCHIVES]
    groups.extend((c["sha256"], ext.pictures(clips, c)) for c in meta)
    pins = {}
    with ThreadPoolExecutor(5) as pool:
        for name, frames in groups:
            pins[name] = record(dest / name, plan, frames, verified[name], net, pool)
            print(len(pins), name[:12], flush=True)
    require(set(pins) == set(verified))
    key = seal(dest / "predictions.json", dict(policy=plan, pins=pins))
    predictions = {
        n: restore(dest / n, plan, p)
        for n, p in read(dest, "predictions", key)["pins"].items()
    }
    locked = read(base, "locked", read(base, "report", BASELINE)["locked"])
    require(read(base, "plan", locked["plan"])["weights"] == [PRIMARY, SECONDARY])
    masks = {
        name: segmentation(
            source,
            name,
            predictions[name],
            read(base, name, locked["predictions"][name])["rows"],
            cut,
        )
        for name in ext.fesb.ARCHIVES
    }
    movies = {m["file"]: summary(predictions[m["sha256"]], cut) for m in meta}
    return seal(
        dest / "report.json", dict(predictions=key, fesb=masks, firesense=movies)
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("model", "base", "source", "clips", "out"):
        parser.add_argument(name, type=Path)
    print(run(**vars(parser.parse_args())))

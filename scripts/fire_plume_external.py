"""Replay two previously opened smoke collections. No live alarms or training."""

import argparse
from fractions import Fraction
from io import BytesIO
from itertools import islice
import json
from pathlib import Path
import zipfile

import cv2
from PIL import Image
import torch

from generic_agents import fire_watch_focus as focus
from scripts import fire_alert_video as video
from scripts import fire_fesb as fesb
from scripts import fire_plume_quality as detector
from scripts import fire_plume_quality_fit as fit
from scripts.fire_plume_quality_assess import MODEL
from scripts.fire_refine_data import checked, checksum, code, read, require, seal
from scripts.fire_site_report import MARGIN, eligible

LIMIT = 0.1427674991046401
BATCH = 48


def cadence(clock, scale):
    """First frame, then first original presentation at least 250 ms later."""
    scale = Fraction(scale)
    require(bool(clock) and scale > 0 and all(type(t) is int for t in clock))
    require(all(a < b for a, b in zip(clock, clock[1:])))
    last = None
    for i, pts in enumerate(clock):
        if last is None or (pts - last) * scale >= Fraction(1, 4):
            yield i, float((pts - clock[0]) * scale)
            last = pts


def photographs(root, name):
    start, count, pin, _ = fesb.ARCHIVES[name]
    # Do not even decompress masks during prediction.
    with zipfile.ZipFile(BytesIO(checked(root / (name + ".zip"), pin))) as archive:
        for i in range(start, start + count):
            yield (
                i,
                None,
                archive.read(f"{name}/Dim{i:04d}.jpeg"),
                list(fesb.SHAPE[::-1]),
            )


def pictures(root, meta):
    src = root / meta["file"]
    checked(src, meta["sha256"])
    clock = json.loads(checked(root / meta["pts_file"], meta["pts_sha256"]))
    require(len(clock) == meta["decoded_frames"])
    retained = dict(cadence(clock, meta["time_base"]))
    cap = cv2.VideoCapture(str(src))
    try:
        for i in range(len(clock)):
            ok, bgr = cap.read()
            require(ok and bgr.shape[:2] == (meta["height"], meta["width"]))
            if i in retained:
                image = Image.fromarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
                image.thumbnail((1280, 720))
                buf = BytesIO()
                image.save(buf, format="JPEG", quality=72, optimize=False)
                yield i, retained[i], buf.getvalue(), list(image.size)
        require(not cap.read()[0])
    finally:
        cap.release()


def fingerprint(body):
    return checksum(
        json.dumps(
            body, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    )


def checkpoint(folder, key, plan, frames, predict):
    """Atomic immutable receipt. A retry must match both images and the policy."""
    path = folder / (key + ".json")
    inputs = [dict(frame=i, media=t, jpeg=checksum(raw)) for i, t, raw, _ in frames]
    if path.exists():
        packet = json.loads(path.read_bytes())
        data = packet["body"]
        require(packet["digest"] == fingerprint(data))
    else:
        points = predict(frames)
        data = dict(plan=plan, inputs=inputs, points=points)
        packet = dict(body=data, digest=fingerprint(data))
    require(
        data["plan"] == plan
        and data["inputs"] == inputs
        and len(data["points"]) == len(inputs)
    )
    for p in data["points"]:
        x, y, u, v = p["box"]
        require(0 <= x < u <= 1 and 0 <= y < v <= 1 and 0 <= p["score"] <= 1)
    return seal(path, packet)


def freeze(folder, plan, groups, predict):
    index = {}
    for name, frames in groups:
        require(name not in index)
        index[name] = []
        while batch := list(islice(frames, BATCH)):
            key = f"{name}-{len(index[name]):03d}"
            pin = checkpoint(folder, key, plan, batch, predict)
            index[name].append([key, pin])
        require(index[name])
        print(name, len(index[name]), flush=True)
    return seal(folder / "predictions.json", dict(plan=plan, groups=index))


def restore_predictions(folder, plan, pin):
    saved = read(folder, "predictions", pin)
    require(saved["plan"] == plan)
    groups = {}
    for name, receipts in saved["groups"].items():
        rows = []
        for n, (key, digest) in enumerate(receipts):
            require(key == f"{name}-{n:03d}")
            packet = read(folder, key, digest)
            data = packet["body"]
            require(data["plan"] == plan and fingerprint(data) == packet["digest"])
            for image, point in zip(data["inputs"], data["points"], strict=True):
                rows.append(dict(**image, **point))
        require(rows and all(a["frame"] < b["frame"] for a, b in zip(rows, rows[1:])))
        groups[name] = rows
    return groups


def candidate(row):
    if eligible(row["score"], LIMIT):
        return focus.compact(row["box"])


def segmentation(rows, truth):
    marked = []
    hits = []
    hints = []
    misses = []
    for row, (frame, photo, mask_bytes) in zip(rows, truth, strict=True):
        require(
            row["frame"] == frame
            and row["jpeg"] == checksum(photo)
            and row["media"] is None
        )
        mask = fesb.truth(mask_bytes)
        if mask.any():
            marked.append(frame)
        box = candidate(row)
        if box:
            hints.append(frame)
            if fesb.locate(mask, row["score"], box)["center"]:
                hits.append(frame)
            elif not mask.any():
                misses.append(frame)
    return dict(
        frames=len(rows),
        marked=len(marked),
        first_marked=marked[0] if marked else None,
        hints=len(hints),
        on_unmarked=len(misses),
        located=len(hits),
        first_located=hits[0] if hits else None,
        first_frame_hit=marked[0] in hits if marked else None,
    )


def responses(rows):
    require(
        rows[0]["media"] == 0
        and all(a["media"] < b["media"] for a, b in zip(rows, rows[1:]))
    )
    hints = [p["media"] for p in rows if candidate(p)]
    return dict(
        samples=len(rows), hints=len(hints), first_media=hints[0] if hints else None
    )


def run(model, source, clips, folder, device):
    net, cuts = fit.restore(model, MODEL)
    require(cuts["quality"]["single"]["limit"] == LIMIT)
    net.to(device)
    manifest = json.loads(checked(clips / "manifest.json", video.MANIFEST))
    require(len(manifest) == len({c["sha256"] for c in manifest}) == 22)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    plan = seal(
        folder / "policy.json",
        dict(
            single=True,
            head="quality",
            limit=LIMIT,
            margin=MARGIN,
            model=MODEL,
            firesense=video.MANIFEST,
            fesb={k: v[2] for k, v in fesb.ARCHIVES.items()},
            device=device,
            torch=torch.__version__,
            cv2=cv2.__version__,
            pillow=Image.__version__,
            interval_ms=250,
            phase=0,
            focus=checksum(Path(focus.__file__).read_bytes()),
            code=code(
                "fire_plume_external",
                "fire_plume_quality",
                "fire_site_data",
                "fire_site_report",
                "fire_fesb",
            ),
        ),
    )

    def infer(frames):
        images = [detector.current(raw, size) for _, _, raw, size in frames]
        return [
            p["quality"][0]
            for p in detector.forecast(net, images, [False] * len(images), device)
        ]

    groups = [(name, photographs(source, name)) for name in fesb.ARCHIVES]
    groups.extend((c["sha256"], pictures(clips, c)) for c in manifest)
    pin = freeze(folder, plan, groups, infer)
    predicted = restore_predictions(folder, plan, pin)
    require(set(predicted) == {name for name, _ in groups})
    masks = {
        name: segmentation(predicted[name], fesb.archive(source, name))
        for name in fesb.ARCHIVES
    }
    recordings = {
        c["file"]: dict(**responses(predicted[c["sha256"]]), category=c["category"])
        for c in manifest
    }
    digest = seal(
        folder / "report.json", dict(predictions=pin, fesb=masks, firesense=recordings)
    )
    print("report", digest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("model", "source", "clips", "folder"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--device", choices=("cpu", "mps"), default="mps")
    cv2.setNumThreads(1)
    torch.set_num_threads(1)
    run(**vars(parser.parse_args()))

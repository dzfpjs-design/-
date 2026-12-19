"""Replay separately sourced short sequences through the watch codec and current models."""

import argparse
from datetime import datetime
from fractions import Fraction
from io import BytesIO
from itertools import groupby
import json
from pathlib import Path

from PIL import Image

from scripts.fire_bench import checksum
from scripts.fire_feature_maps import checked, seal, store
from scripts.fire_prior_cues import require

INPUT = "1f993df53deb337770dc0bffa2c3121660780c4228d65c4868b13b306206ccdf"


def unique(rows):
    seen = set()
    groups = set()
    for group, seq in groupby(rows, key=lambda s: s["group"]):
        require(group not in groups)
        groups.add(group)
        previous = None
        for item in seq:
            stamp = datetime.fromisoformat(item["clock"])
            if previous is None:
                first = stamp
            else:
                require(
                    item["camera"] == previous["camera"]
                    and 1 <= item["elapsed_s"] - previous["elapsed_s"] <= 10
                )
            require(item["elapsed_s"] == (stamp - first).total_seconds())
            if item["digest"] not in seen:
                seen.add(item["digest"])
                yield item
            else:
                require(previous is not None and item["digest"] == previous["digest"])
            previous = item


def packet(folder, dest, group):
    import av
    from generic_agents.instance_live_video_runner import picture

    require(av.__version__ == "16.1.0")
    codec = av.CodecContext.create("libx264", "w")
    codec.width, codec.height = 1280, 720
    codec.pix_fmt = "yuv420p"
    codec.time_base = Fraction(1, 1)
    codec.framerate = Fraction(1, 1)
    codec.options = dict(crf="23", preset="veryfast", tune="zerolatency", g="30", bf="0", threads="2")
    decoder = av.CodecContext.create("h264", "r")
    decoder.thread_count = 1
    for row in group:
        file = (folder / row["file"]).resolve()
        require(file.is_relative_to(folder.resolve()))
        with Image.open(BytesIO(checked(file, row["digest"]))) as source:
            require(list(source.size) == row["size"] == [1280, 720])
            frame = av.VideoFrame.from_image(source.convert("RGB")).reformat(format="yuv420p")
        frame.pts = row["elapsed_s"]
        (encoded,) = codec.encode(frame)
        (decoded,) = decoder.decode(encoded)
        require(not encoded.is_corrupt and not decoded.is_corrupt and decoded.pts == frame.pts)
        raw = picture(decoded)
        with Image.open(BytesIO(raw)) as image:
            size = list(image.size)
        pin = store(dest / (row["digest"] + ".watch.jpg"), raw)
        yield dict(
            group=row["group"],
            stamp=frame.pts,
            digest=row["digest"],
            watch=pin,
            size=size,
            packet=checksum(bytes(encoded)),
        )
    require(not codec.encode(None) and not decoder.decode(None))


def prepare(folder, dest):
    seq = list(unique(json.loads(checked(folder / "inputs.json", INPUT))))
    require(len(seq) == 111 and len({r["group"] for r in seq}) == 8)
    images = [
        row for _, group in groupby(seq, key=lambda r: r["group"]) for row in packet(folder, dest, group)
    ]
    require(len({item["watch"] for item in images}) == len(seq))
    return seal(dest / "decoded.json", dict(inputs=INPUT, rows=images))


def baseline(dest, pin):
    from scripts.fire_camera_jpeg import detector, probe

    meta = json.loads(checked(dest / "decoded.json", pin))
    require(meta["inputs"] == INPUT)
    model = detector()
    results = []
    for row in meta["rows"]:
        raw = checked(dest / (row["digest"] + ".watch.jpg"), row["watch"])
        # Relative time, each group has its own detector state.
        scores = probe(model, "site-" + row["group"], 946684800 + row["stamp"], raw, 72)
        require(scores["sha"] == row["watch"] and scores["secondary"] is not None)
        results.append(scores)
    return seal(
        dest / "current.json",
        dict(input=pin, models=[model.primary.digest, model.secondary.digest], scores=results),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("dest", type=Path)
    parser.add_argument("--input")
    args = parser.parse_args()
    print(baseline(args.dest, args.input) if args.input else prepare(args.folder, args.dest))

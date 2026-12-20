"""Audit Project X frame numbers. Prefix dates are not incident IDs or capture clocks."""

import argparse
from collections import Counter, defaultdict
from datetime import datetime
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
from xml.etree import ElementTree
from zipfile import ZipFile

from scripts.fire_projectx_source import (
    SAMPLED,
    Window,
    inputs,
    file_hash,
    INNER,
    RANGES,
)
from scripts.fire_blind_infer import check, digest, freeze

# Time ordering limits reuse. Identity and cross-corpus overlap must be established separately.
RESERVE_FROM = 2017


def label(raw):
    check(
        len(raw) <= 8 * 1024**2 and b"<!DOCTYPE" not in raw and b"<!ENTITY" not in raw
    )
    xml = ElementTree.fromstring(raw)
    task = xml.find("meta/task")
    check(task is not None and task.findtext("mode") == "interpolation")
    count = int(task.findtext("size"))
    check(
        0 < count <= 1000000
        and int(task.findtext("start_frame")) == 0
        and int(task.findtext("stop_frame")) == count - 1
        and not task.findtext("frame_filter")
    )
    width, height = (
        int(task.findtext("original_size/" + n)) for n in ("width", "height")
    )
    check(0 < width <= 8192 and 0 < height <= 8192)
    frames = defaultdict(list)
    for track in xml.findall("track"):
        check(
            track.get("label").casefold() == "smoke" and track.get("source") == "manual"
        )
        seen = set()
        for element in track.findall("box"):
            idx = int(element.attrib["frame"])
            check(0 <= idx < count and idx not in seen)
            seen.add(idx)
            flags = [element.attrib[k] for k in ("outside", "occluded", "keyframe")]
            check(all(flag in ("0", "1") for flag in flags))
            if "1" in flags[:2]:
                continue
            x, y, u, v = (
                float(element.attrib[k]) for k in ("xtl", "ytl", "xbr", "ybr")
            )
            check(0 <= x < u <= width and 0 <= y < v <= height)
            frames[idx].append(
                dict(
                    box=[x / width, y / height, u / width, v / height],
                    keyframe=flags[2] == "1",
                )
            )
    return count, (width, height), dict(frames)


def catalog(folder):
    pieces = sorted(inputs(folder))
    rows = []
    with ZipFile(Window(pieces)) as outer:
        names = outer.namelist()
        check(len(names) == len(set(names)) == 1365)
        videos = {Path(n).name: n for n in names if n.endswith(".mp4")}
        sources = [n for n in names if n.endswith(".mp4.xml")]
        check(len(videos) == len(sources) == 678)
        for name in sources:
            key = Path(name).stem
            video = outer.getinfo(videos.pop(key))
            check(video.header_offset > outer.getinfo(INNER).header_offset)
            date = key.split("_")[0]
            year = datetime.strptime(date, "%Y%m%d").year
            data = outer.read(name)
            n, size, valid = label(data)
            rows.append(
                dict(
                    id=digest(key),
                    file=key,
                    year=year,
                    day=date,
                    count=n,
                    size=list(size),
                    video=[
                        video.header_offset,
                        video.compress_size,
                        video.file_size,
                        video.CRC,
                    ],
                    labels=sha256(data).hexdigest(),
                    first=min(valid, default=None),
                    pos=len(valid),
                )
            )
    return rows


def inventory(rows):
    groups = {}
    for name, fixed in [("opened", False), ("reserved", True)]:
        subset = [r for r in rows if (r["year"] >= RESERVE_FROM) == fixed]
        groups[name] = dict(
            clips=len(subset),
            prefix_days=len({r["day"] for r in subset}),
            with_visible=sum(r["first"] is not None for r in subset),
            already_visible=sum(r["first"] == 0 for r in subset),
            first_later=sum(bool(r["first"]) for r in subset),
            no_mark=sum(r["first"] is None for r in subset),
        )
    return dict(
        catalog=RANGES["catalog"][2],
        reserve_from=RESERVE_FROM,
        groups=groups,
        independent_fires=None,
        verified_capture_times=None,
        acceptance=False,
        field_evidence=False,
        rows=rows,
    )


def member(name):
    match = re.fullmatch(r"frames_100/([^/]+\.mp4)_frame_(0|[1-9][0-9]*)\.jpg", name)
    check(match is not None, "Unknown thumbnail naming scheme")
    return match[1], int(match[2])


def samples(folder, rows):
    """Select a developer image per sequence using the embedded CVAT index, never a sequence counter."""
    from PIL import Image

    package = folder / "frames.zip"
    meta = json.loads((folder / "frames.json").read_bytes())
    check(
        meta["catalog"] == RANGES["catalog"][2]
        and meta["sha256"] == SAMPLED == file_hash(package)
    )
    ledger = {r["file"]: r for r in rows}
    manifest = defaultdict(dict)
    outcomes = Counter()
    choices = []
    hashes = set()
    with ZipFile(package) as jpg, ZipFile(Window(sorted(inputs(folder)))) as outer:
        for info in jpg.infolist():
            if info.is_dir():
                continue
            key, i = member(info.filename)
            check(
                key in ledger
                and i not in manifest[key]
                and 0 < info.file_size <= 2 * 1024**2
            )
            manifest[key][i] = info
        check(ledger.keys() >= manifest.keys())
        for key, r in ledger.items():
            part = "reserved" if r["year"] >= RESERVE_FROM else "opened"
            images = manifest.get(key, {})
            outcomes[part + "_images"] += len(images)
            if not images:
                outcomes[part + "_no_samples"] += 1
                continue
            if max(images) >= r["count"]:
                outcomes[part + "_invalid_clock"] += 1
                continue
            if part == "reserved":
                continue
            _, _, marks = label(
                outer.read("smokenet-projectx/cvat_labels/" + key + ".xml")
            )
            visible = sorted(set(images) & marks.keys())
            if not visible:
                outcomes["opened_no_sampled_mark"] += 1
                continue
            frame = visible[0]
            item = images[frame]
            raw = jpg.read(item)
            with Image.open(BytesIO(raw)) as picture:
                check(picture.format == "JPEG" and picture.size == (224, 224))
                picture.load()
            pin = sha256(raw).hexdigest()
            if pin in hashes:
                outcomes["repeated_bytes"] += 1
                continue
            hashes.add(pin)
            choices.append(
                dict(
                    id=r["id"],
                    day=r["day"],
                    file=item.filename,
                    sha256=pin,
                    first_label=min(marks),
                    frame=frame,
                    boxes=[v["box"] for v in marks[frame]],
                    keyframe=any(v["keyframe"] for v in marks[frame]),
                )
            )
    return dict(
        archive=meta["sha256"],
        reserve_from=RESERVE_FROM,
        counts=outcomes,
        selected=len(choices),
        records=choices,
        acceptance=False,
        field_evidence=False,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--samples", action="store_true")
    args = parser.parse_args()
    items = catalog(args.folder)
    verified = inventory(items)
    print(freeze(args.folder / "inventory.json", verified), verified["groups"])
    if args.samples:
        records = samples(args.folder, items)
        print(
            freeze(args.folder / "opened.json", records),
            records["selected"],
            records["counts"],
        )

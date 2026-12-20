"""Reproduce the French camera-clock development sample from the Wildfires2025 training split.

No UTC conversion or interpolation. An empty source annotation has unknown visibility.
The first nonempty annotation anchors the window even if a frame repeats.
"""

import argparse
from collections import defaultdict
from datetime import datetime
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import zipfile

from scripts import fire_external_fetch as source
from scripts.fire_blind_infer import Sequence, check, digest, freeze, private_folder

EPOCH = datetime(1970, 1, 1)
INPUTS = "0f479655674346100017db052aeedccf6c0b1ef2a7e28eac6c5b382a7c3f4426"
LABELS = "33dda0887236138c71bdb94121b7311d34a92db631516159582d871d315760bc"
INVENTORY = "2c1690661ded16cbf4dace4d2a8b813f00418fb95abbe277b29f83fa071e6022"


def clock(stem):
    match = source.FRENCH.fullmatch(stem)
    check(match is not None, "Unexpected camera")
    when = datetime.strptime(match[3], "%Y-%m-%dT%H-%M-%S")
    return (
        stem.rsplit("_", 1)[0],
        when.date().isoformat(),
        int((when - EPOCH).total_seconds()),
    )


def select(series):
    """Earliest marked frame of this camera/day, all available frames in [-450,60)."""
    rows = sorted(series)
    check(len({t for t, _, _ in rows}) == len(rows), "Duplicate clock")
    start = next((t for t, marked, _ in rows if marked), None)
    if start is None:
        return []
    window = [(t, t - start, stem) for t, _, stem in rows if -450 <= t - start < 60]
    if not any(-60 < off < 0 for _, off, _ in window):
        return []
    if sum(off >= 0 for _, off, _ in window) < 2 or any(
        start <= t < start + 60 and not marked for t, marked, _ in rows
    ):
        return []
    return window


def candidates(z):
    days = defaultdict(list)
    for meta in z.infolist():
        if not meta.filename.startswith(
            "pyronear2025/data/train/"
        ) or not meta.filename.endswith(".txt"):
            continue
        stem = Path(meta.filename).stem
        if not source.FRENCH.fullmatch(stem):
            continue
        camera, day, t = clock(stem)
        prefix = f"pyronear2025/data/train/{camera.split('_')[1]}/"
        check(meta.filename == prefix + "labels/" + stem + ".txt")
        days[camera, day].append((t, meta.file_size > 0, stem))
    return {
        key: window for key, rows in sorted(days.items()) if (window := select(rows))
    }


def boxes(data):
    result = []
    for line in data.decode("ascii").splitlines():
        cls, x, y, w, h = map(float, line.split())
        check(
            cls == 1
            and 0 <= x - w / 2 < x + w / 2 <= 1
            and 0 <= y - h / 2 < y + h / 2 <= 1,
            "Invalid mark",
        )
        result.append([x - w / 2, y - h / 2, x + w / 2, y + h / 2])
    return result


def verified(path, meta):
    check(
        path.is_file()
        and not path.is_symlink()
        and path.stat().st_size == meta.file_size,
        "Missing or changed member",
    )
    data = path.read_bytes()
    check(zipfile.crc32(data) == meta.CRC, "Member CRC mismatch")
    return data


def jpeg(data):
    from PIL import Image

    with Image.open(BytesIO(data)) as image:
        check(
            image.format == "JPEG"
            and image.width * image.height <= 5_000_000
            and image.getexif().get(274, 1) == 1
        )
        pixels = image.convert("RGB").tobytes()
        return list(image.size), sha256(pixels).hexdigest()


def unique(rows):
    """Repeated pixels count once. Drop conflicting views without moving their first mark."""
    first = {}
    conflict = False
    kept = []
    for item in rows:
        key = (tuple(item["size"]), item["pixels"])
        if key in first:
            earlier = first[key]
            item["repeat_of"] = earlier["stamp"]
            if item["boxes"] != earlier["boxes"]:
                conflict = True
            continue
        first[key] = item
        kept.append(item)
    if conflict:
        return [], "conflicting_marks"
    if sum(bool(item["boxes"]) for item in kept) < 2:
        return [], "too_few_marked_frames"
    if not any(-60 < item["offset"] < 0 for item in kept):
        return [], "no_recent_history"
    return kept, None


def documents(groups):
    inputs, truth, inventory = [], [], []
    seen = set()
    for (camera, day), rows in groups.items():
        key = digest(["fr-dev", camera, day])[:32]
        retained, reason = unique(rows)
        inventory.append(
            dict(camera=camera, day=day, key=key, excluded=reason, frames=rows)
        )
        if not retained:
            continue
        view, marks = [], []
        for row in retained:
            check(row["pixels"] not in seen, "Repeated view across days or cameras")
            seen.add(row["pixels"])
            capture = dict(stamp=row["stamp"], sha256=row["sha256"])
            view.append(dict(**capture, file="frames/" + row["stem"] + ".jpg"))
            marks.append(dict(**capture, boxes=row["boxes"]))
        inputs.append(dict(key=key, frames=view))
        truth.append(dict(key=key, group=digest(["fr-day", day])[:32], frames=marks))
    archive = dict(
        url=source.URL,
        central=source.CENTRAL_SHA,
        split="train",
        timezone=None,
        timing="wall_clock_filename_seconds",
        field_evidence=False,
        acceptance=False,
        groups=inventory,
    )
    return [
        ("inventory", archive, INVENTORY),
        ("labels", truth, LABELS),
        ("inputs", inputs, INPUTS),
    ]


def export(groups, out):
    for name, rows, pin in documents(groups):
        check(pin == digest(rows), "Changed archive")
        freeze(out / (name + ".json"), rows)


def prepare(cache, out, fetch=False):
    """Only the approved training JPEGs can be downloaded. Pin all local labels to ZIP metadata."""
    directory = cache / "archive-central.zip.tail"
    check(
        directory.is_file()
        and not directory.is_symlink()
        and not (cache / "labels").is_symlink()
    )
    raw = directory.read_bytes()
    check(source.sha(raw) == source.CENTRAL_SHA)
    for folder in (out, out / "frames"):
        folder.mkdir(mode=0o700, exist_ok=True)
        private_folder(folder)
    with zipfile.ZipFile(source.Segment(source.DIRECTORY, raw)) as z:
        images = {}
        groups = {}
        for (camera, day), series in candidates(z).items():
            prefix = f"pyronear2025/data/train/{camera.split('_')[1]}/"
            rows = []
            for stamp, offset, stem in series:
                item = z.getinfo(prefix + stem + ".jpg")
                check(
                    0 < item.file_size <= 4_000_000
                    and item.compress_size <= 4_000_000
                    and item.compress_type in (0, 8)
                    and not item.flag_bits & 1
                )
                images[stem] = item
                meta = z.getinfo(prefix + "labels/" + stem + ".txt")
                check(meta.file_size <= 32768)
                label = verified(cache / "labels" / (stem + ".txt"), meta)
                marks = boxes(label)
                check(bool(marks) == (offset >= 0))
                rows.append(
                    dict(
                        stamp=stamp,
                        offset=offset,
                        stem=stem,
                        boxes=marks,
                        annotation=source.sha(label),
                    )
                )
            groups[camera, day] = rows
        check(
            len(groups) == 96
            and len(images) == 635
            and sum(i.compress_size for i in images.values()) == 66_119_025
        )
        if fetch:
            check(
                not any(
                    p.is_symlink()
                    for folder in (out, out / "frames")
                    for p in folder.iterdir()
                )
            )
            source.fetch(out, z, images, ".jpg")
        for series in groups.values():
            for row in series:
                stem = row["stem"]
                raw = verified(out / "frames" / (stem + ".jpg"), images[stem])
                row["size"], row["pixels"] = jpeg(raw)
                row["sha256"] = source.sha(raw)
    export(groups, out)


def read(folder, name, pin):
    private_folder(folder)
    path = folder / (name + ".json")
    check(path.is_file() and not path.is_symlink())
    data = path.read_bytes()
    check(source.sha(data) == pin, "Changed sample")
    return json.loads(data)


def sequences(folder):
    """Load pixel references and filenames only, without access to annotation JSON."""
    views = read(folder, "inputs", INPUTS)
    private_folder(folder / "frames")
    return [
        Sequence(
            view["key"],
            tuple(x["stamp"] for x in view["frames"]),
            tuple(x["sha256"] for x in view["frames"]),
            folder.resolve(),
            tuple(x["file"] for x in view["frames"]),
        )
        for view in views
    ]


def labels(folder):
    return {
        view["key"]: dict(
            group=view["group"],
            kind="smoke",
            gap=None,
            frames={
                x["stamp"]: (
                    "smoke" if x["boxes"] else "unknown",
                    x["boxes"],
                    x["sha256"],
                )
                for x in view["frames"]
            },
        )
        for view in read(folder, "labels", LABELS)
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--fetch", action="store_true")
    args = parser.parse_args()
    prepare(args.cache, args.out, args.fetch)

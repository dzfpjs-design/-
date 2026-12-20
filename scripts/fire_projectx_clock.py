"""Recover the printed clock of ten opened Nevada-development clips, without the player clock.

Run separately from ONNX/OpenCV. No network call or live service is needed.
"""

import argparse
from datetime import datetime
from hashlib import sha256
import io
import json
from pathlib import Path
import re
from zipfile import ZipFile

from scripts import fire_projectx_source as source, fire_projectx_frames as frames
from scripts.fire_blind_infer import check, freeze, digest, Sequence
from scripts.fire_blind_server import private_folder, publish

INDEX = "3ad92cd7f57c5fc649202611526631e39358f885c32c3f3784aa76464e088b03"
CLOCK_PIN = "759ad0b1a057e075feee9cc89513a9bb973679e97b3668957461f2ed686212ba"
STRIP_PIN = "d993e7352a0b1a189700288e836f804edacdf2b34430926a571d35291e4c4cf5"
# Manually transcribed character positions from frame zero of the first pinned video.
GLYPHS = "0123456789XYZPT:.+- "
COLUMNS = [
    37,
    19,
    55,
    87,
    23,
    90,
    29,
    31,
    21,
    39,
    25,
    34,
    42,
    48,
    49,
    18,
    22,
    27,
    4,
    15,
]
CLOCK = re.compile(r" (20\d\d:\d\d:\d\d \d\d:\d\d:\d\d\.\d\d)$")
POSE = re.compile(r" X:([+-]\d{1,3}\.\d\d) Y:([+-]\d{1,2}\.\d\d) Z:(\d{1,2}\.\d) PTZ:")
# The only images retained for comparison cover a fixed, symmetric
# radius around the supplied development annotation. The clock audit spans the entire video.
RADIUS = 80


def read(path, pin):
    check(path.is_file() and not path.is_symlink())
    data = path.read_bytes()
    check(sha256(data).hexdigest() == pin, "Pinned record changed")
    return json.loads(data)


def records(folder):
    """Bind to the previous 10 raw digests. Never request a new archive member."""
    cache = folder / "originals"
    private_folder(cache)
    index = read(cache / "index.json", INDEX)
    plan = read(cache / "plan.json", index["plan"])
    saved = {
        path.stem: json.loads(path.read_bytes())
        for path in cache.glob("*.json")
        if re.fullmatch(r"[a-f0-9]{64}", path.stem) and not path.is_symlink()
    }
    check(digest(saved) == index["rows"] and len(saved) == 10)
    by_id = {v["id"]: v for v in saved.values()}
    check(len(by_id) == 10 and set(by_id) == {k for k, _ in plan["subset"]})
    allowed = {
        r["id"]: r for r in frames.catalog(folder) if r["year"] < frames.RESERVE_FROM
    }
    out = []
    for k, n in plan["subset"]:
        entry, rec = allowed[k], by_id[k]
        check(entry["first"] > 0 and rec["frame"] == n and entry["size"] == [1280, 720])
        check(
            rec["label_count"] == entry["count"] and rec["source_size"] == [1920, 1080]
        )
        delta = rec["source_count"] - entry["count"]
        check(0 <= delta <= 7)
        out.append(dict(**entry, raw=rec["video"], delta=delta))
    return out


def cached_video(folder, row):
    pieces = source.inputs(folder)
    start = row["video"][0]
    with ZipFile(source.Window(sorted(pieces))) as archive:
        end = min(
            [archive.start_dir]
            + [i.header_offset for i in archive.infolist() if i.header_offset > start]
        )
    check(0 < end - start < 21 * 1024**2)
    for a in range(start, end, source.CHUNK):
        path = folder / "originals" / f"{a}.bin"
        b = min(end, a + source.CHUNK)
        check(path.is_file() and not path.is_symlink() and path.stat().st_size == b - a)
        pieces.append((a, b, path, source.file_hash(path)))
    with ZipFile(source.Window(sorted(pieces))) as archive:
        entry = archive.getinfo("smokenet-projectx/raw_data/" + row["file"])
        check(entry.header_offset == start and entry.file_size <= 32 * 1024**2)
        raw = archive.read(entry)
    check(sha256(raw).hexdigest() == row["raw"], "Unverified raw video")
    return raw


def cells(strip):
    """13-pixel columns in a single 1920-wide, bottom aligned status bar."""
    import numpy as np

    check(strip.shape == (26, 1920) and strip.dtype == np.uint8)
    return strip[4:23, 2:1913].reshape(19, 147, 13).transpose(1, 0, 2).reshape(147, -1)


def parse(line):
    clock = CLOCK.search(line)
    poses = POSE.findall(line)
    if not clock or len(poses) != 1:
        return None
    try:
        t = datetime.strptime(clock[1], "%Y:%m:%d %H:%M:%S.%f")
    except ValueError:
        return None
    x, y, z = map(float, poses[0])
    if not (t.year == 2016 and abs(x) <= 360 and abs(y) <= 90 and 1 <= z <= 99):
        return None
    return [
        t.isoformat(timespec="milliseconds"),
        poses[0][0] + "/" + poses[0][1] + "/" + poses[0][2],
    ]


class Grid:
    def __init__(self, strip):
        import numpy as np

        self.bank = cells(strip)[COLUMNS]
        check(np.unique((self.bank > 128), axis=0).shape[0] == len(GLYPHS))
        check(
            self.read(strip) == ["2016-06-03T15:00:00.310", "+86.78/-0.90/1.6"],
            "Bad reference",
        )

    def read(self, strip):
        import numpy as np

        grid = cells(strip)
        readings = []
        for cut in (105, 150):
            # Compare the entire raster. Unreadable symbols are not guessed from nearby frames.
            refs = (self.bank > cut).astype(np.float32)
            test = (grid > cut).astype(np.float32)
            dist = test.sum(1)[:, None] + refs.sum(1) - 2 * (test @ refs.T)
            best = dist.argmin(1)
            top = np.partition(dist, 1, axis=1)[:, :2]
            ok = (top[:, 0] <= 18) & (top[:, 1] - top[:, 0] >= 6)
            text = "".join(
                GLYPHS[i] if good else "?" for i, good in zip(best, ok, strict=True)
            )
            readings.append(parse(text.rstrip()))
        return readings[0] if readings[0] == readings[1] else None


def ticks(stamp):
    # Naive subtraction is intentional. The display provides no UTC offset.
    diff = datetime.fromisoformat(stamp) - datetime(1970, 1, 1)
    return (diff.days * 86400 + diff.seconds) * 100 + diff.microseconds // 10000


def prepare(folder):
    folder.mkdir(mode=0o700, exist_ok=True)
    private_folder(folder)
    return folder


def save(path, raw):
    pin = sha256(raw).hexdigest()
    if path.exists():
        check(not path.is_symlink() and source.file_hash(path) == pin, "Frame changed")
    else:
        publish(path, raw)
    return pin


def stream(raw):
    import av
    import numpy as np

    opts = {"enable_drefs": "0", "use_absolute_path": "0"}
    with av.open(io.BytesIO(raw), mode="r", format="mov", options=opts) as clip:
        (track,) = clip.streams.video
        check(
            track.width == 1920
            and track.height == 1080
            and 1400 <= track.frames <= 1600
        )
        track.thread_type = "FRAME"
        track.thread_count = 5
        last = None
        for i, frame in enumerate(clip.decode(video=0)):
            check(not frame.is_corrupt and frame.width == 1920 and frame.height == 1080)
            check(
                frame.format.name in ("yuv420p", "yuvj420p") and frame.pts is not None
            )
            check(last is None or last < frame.pts)
            last = frame.pts
            plane = frame.planes[0]
            y = np.frombuffer(
                plane, dtype=np.uint8, count=1080 * plane.line_size
            ).reshape(1080, -1)
            yield i, frame, y[-26:, :1920].copy()
        check(i + 1 == track.frames)


def measure(folder, out, row, reader):
    from PIL import Image

    target = prepare(out / row["id"])
    data = []
    for i, frame, strip in stream(cached_video(folder, row)):
        if reader is None:
            reader = Grid(strip)
        reading = reader.read(strip)
        record = [frame.pts, reading, None]
        if abs(i - row["first"]) <= RADIUS:
            buf = io.BytesIO()
            Image.fromarray(strip).save(buf, format="PNG")
            save(target / f"{i}.png", buf.getvalue())
            buf = io.BytesIO()
            view = frame.to_image()
            view.paste((0, 0, 0), (0, 1054, 1920, 1080))
            view.save(buf, format="JPEG", quality=95, subsampling=0)
            record[2] = save(target / f"{i}.jpg", buf.getvalue())
        data.append(record)
    check(len(data) == row["count"] + row["delta"])
    ledger = dict(video=row["raw"], frames=data)
    pin = freeze(target / "clock.json", ledger)
    return reader, pin, data


def segments(data):
    """Only one observation per exposure. Never carry history across changed angles or outages."""
    current = []
    prev = None
    seen = set()
    latest = None
    for i, (_, clock, h) in enumerate(data):
        if not clock or not h:
            if current:
                yield current
            current = []
            continue
        t = ticks(clock[0])
        if latest is not None and t <= latest:
            if current and (t < latest or prev[1] != clock[1]):
                yield current
                current = []
            continue
        latest = t
        if current and (prev[1] != clock[1] or t - ticks(prev[0]) > 1000):
            yield current
            current = []
        if h in seen:
            continue
        seen.add(h)
        current.append(i)
        prev = clock
    if current:
        yield current


def load(out):
    private_folder(out)
    plan = read(out / "index.json", CLOCK_PIN)
    strips = {}
    for path in out.glob("*/*.png"):
        check(not path.is_symlink() and not path.parent.is_symlink())
        strips[str(path.relative_to(out))] = source.file_hash(path)
    check(digest(strips) == STRIP_PIN, "Changed camera strip")
    check(
        plan["index"] == INDEX and not plan["acceptance"] and not plan["field_evidence"]
    )
    check(len(plan["clocks"]) == 10)
    views = []
    unique = set()
    for key, pin in sorted(plan["clocks"].items()):
        check(re.fullmatch("[a-f0-9]{64}", key))
        folder = out / key
        private_folder(folder)
        data = read(folder / "clock.json", pin)["frames"]
        for indices in segments(data):
            names = tuple(f"{i}.jpg" for i in indices)
            hashes = tuple(data[i][2] for i in indices)
            check(
                not unique.intersection(hashes) and len(hashes) == len(set(hashes)),
                "Duplicate scene pixels",
            )
            unique.update(hashes)
            s = Sequence(
                digest([key, indices])[:32],
                tuple(ticks(data[i][1][0]) / 100 for i in indices),
                hashes,
                folder,
                names,
            )
            s.identity()
            views.append(s)
    return views


def run(folder, out):
    import av
    import PIL
    import numpy

    prepare(out)
    rows = records(folder)
    reader = None
    pins = {}
    for r in rows:
        reader, pin, data = measure(folder, out, r, reader)
        pins[r["id"]] = pin
        print(
            len(pins),
            len(data),
            sum(bool(x[1]) for x in data),
            len(list(segments(data))),
            flush=True,
        )
    freeze(
        out / "index.json",
        dict(
            index=INDEX,
            clocks=pins,
            acceptance=False,
            field_evidence=False,
            versions=[av.__version__, PIL.__version__, numpy.__version__],
        ),
    )
    views = load(out)
    print("Views/frames", len(views), sum(len(s.epochs) for s in views))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("archive", type=Path)
    cli.add_argument("output", type=Path)
    args = cli.parse_args()
    run(args.archive, args.output)

"""Read printed camera clocks only. Never use the archive date, frame rate or incident time."""
import argparse
from datetime import datetime
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re

from scripts.fire_blind_infer import check, freeze
from scripts.fire_blind_server import private_folder
from scripts.fire_projectx_hold import PLAN, LIMIT, SEAL

# Width, height and distance of the first glyph row from the bottom.
STYLES = {
    "001977e5b013": (13, 16, 20), "0f13c609dcee": (10, 12, 19),
    "1a1cef73a5ad": (13, 16, 25), "20f53c8be7d9": (15, 18, 24),
    "2850ec6e42c0": None,  # Screen recording, variable alignment and rewinds.
    "3342eb3d87c4": (13, 16, 20), "35997027823c": (13, 16, 20),
    "6e27523cb5d7": (15, 18, 24), "760f764b1b26": (13, 16, 20),
}
# Transcribed clock strips. These are metadata anchors, never annotation or prediction inputs.
# Coordinates are in the original 1920-wide luminance plane.
ANCHORS = (
    ("1a1cef73a5ad", 0, 861, "2018/08/06 13:00:05.71"),
    ("1a1cef73a5ad", 2, 861, "2018/08/06 13:00:25.71"),
    ("1a1cef73a5ad", 6, 861, "2018/08/06 13:01:45.71"),
    ("1a1cef73a5ad", 10, 861, "2018/08/06 13:03:15.69"),
    ("3342eb3d87c4", 0, 990, "2018/04/26 17:00:01.57"),
    ("35997027823c", 0, 964, "2018/09/04 15:00:00.45"),
    ("001977e5b013", 24, 1029, "2018/06/27 15:00:54.13"),
    ("760f764b1b26", 0, 1068, "2017:07:07 14:59:59.67"),
    ("20f53c8be7d9", 0, 1233, "2020/02/17 13:03:37.87"),
    ("20f53c8be7d9", 9, 1233, "2020/02/17 13:03:54.88"),
    ("6e27523cb5d7", 0, 903, "2020/06/24 13:00:00.98"),
    ("0f13c609dcee", 0, 633, "2017/08/29 15:00:01.16"),
    ("0f13c609dcee", 9, 633, "2017/08/29 15:00:16.62"),
    ("0f13c609dcee", 29, 633, "2017/08/29 15:01:04.83"),
)
STAMP = re.compile(r"20\d\d([/:])\d\d\1\d\d \d\d:\d\d:\d\d\.\d\d")


def parse(line):
    if not STAMP.fullmatch(line):
        return None
    try:
        return datetime.strptime(line.replace("/", ":"), "%Y:%m:%d %H:%M:%S.%f").isoformat(timespec="milliseconds")
    except ValueError:
        return None


class Clock:
    """Match entire cells under two binarizations. Refuse collisions, blanks and uncertain digits."""

    def __init__(self, width, height, anchors):
        import numpy as np
        self.w = width
        self.h = height
        self.limit = max(8, width * height // 12)
        self.margin = max(4, width * height // 32)
        self.banks = {}
        check(anchors)
        # The 10-pixel font has a 2x2 decimal point, entirely below 150.
        self.low, self.high = (100, 130) if width == 10 else (110, 150)
        for cut in (self.low, self.high):
            labels, refs = [], []
            for strip, x, line in anchors:
                check(parse(line) and 0 <= x <= strip.shape[1] - width * len(line))
                data = self.cells(strip, x) > cut
                for token, cell in zip(line, data, strict=True):
                    labels.append(token)
                    refs.append(cell)
            check(set("0123456789 :.").issubset(labels))
            glyphs = sorted(set(labels))
            refs = np.array(refs, dtype=np.float32)
            order = np.argsort(labels)
            refs = refs[order]
            self.banks[cut] = (glyphs, refs, np.unique(np.array(labels)[order], return_index=True)[1])
        for strip, x, line in anchors:
            check(self.read(strip) == (parse(line), x), "Clock reference does not verify")

    def cells(self, strip, x):
        return strip[:, x:x+22*self.w].reshape(self.h, 22, self.w).transpose(1, 0, 2).reshape(22, -1)

    def line(self, strip, x, cut):
        import numpy as np
        labels, refs, indices = self.banks[cut]
        cells = (self.cells(strip, x) > cut).astype(np.float32)
        distances = cells.sum(1)[:, None] + refs.sum(1) - 2 * cells @ refs.T
        scores = np.minimum.reduceat(distances, indices, axis=1)
        top = np.partition(scores, 1, axis=1)[:, :2]
        if np.any(top[:, 0] > self.limit) or np.any(top[:, 1] - top[:, 0] < self.margin):
            return None
        return parse("".join(labels[k] for k in scores.argmin(1)))

    def read(self, strip):
        import numpy as np
        check(strip.dtype == np.uint8 and strip.ndim == 2 and strip.shape[0] == self.h)
        check(strip.shape[1] >= 22*self.w)
        # The printed date moves when the camera operator or PTZ settings change.
        labels, refs, starts = self.banks[self.high]
        k = labels.index("2")
        ref = refs[starts[k]:starts[k+1]]
        # Every passing first digit must pass this lower bound on its mismatch.
        dark = (strip > self.high).sum(axis=0)
        cols = np.lib.stride_tricks.sliding_window_view(dark, self.w)[:strip.shape[1]-22*self.w+1]
        shape = ref.reshape(-1, self.h, self.w).sum(axis=1)
        offsets = np.where((np.abs(cols[:, None, :] - shape).sum(axis=2) <= self.limit).any(axis=1))[0]
        found = []
        for offset in offsets:
            x = int(offset)
            time = self.line(strip, x, self.high)
            if time and time == self.line(strip, x, self.low):
                found.append((time, x))
        return found[0] if len(found) == 1 else None


def bands(raw, style, limit=None):
    import av
    import numpy as np
    with av.open(BytesIO(raw), format="mov", options={"enable_drefs": "0", "use_absolute_path": "0"}) as f:
        track, = f.streams.video
        check(track.height == 1080 and track.width in (1900, 1920) and track.codec_context.name == "h264")
        check(0 < track.frames <= 4000 and (track.width == 1920 or style is None))
        track.thread_type = "FRAME"
        track.thread_count = 4
        last = None
        total = 0
        for frame in f.decode(video=0):
            check(not frame.is_corrupt and frame.format.name in ("yuv420p", "yuvj420p"))
            check(frame.height == track.height and frame.width == track.width and frame.pts is not None)
            check(last is None or last < frame.pts)
            last = frame.pts
            strip = None
            if style:
                _, height, bottom = style
                plane = frame.planes[0]
                start = (frame.height-bottom)*plane.line_size
                strip = np.frombuffer(plane, np.uint8, height*plane.line_size, start).reshape(
                    height, -1)[:, :frame.width].copy()
            yield total, int(last), strip
            total += 1
            if limit is not None and total >= limit:
                return
        check(total == track.frames)


def inputs(folder):
    private_folder(folder)
    manifest = folder / "sealed.json"
    check(not manifest.is_symlink() and sha256(manifest.read_bytes()).hexdigest() == SEAL)
    data = json.loads(manifest.read_bytes())
    check(data["plan"] == PLAN and not data["training"] and not data["field_evidence"])
    keys = {key[:12]:key for key in data["clips"]}
    check(len(keys) == len(data["clips"]) and keys.keys() == STYLES.keys())

    def load(tag):
        key = keys[tag]
        record = data["clips"][key]
        path = folder / (key + ".mp4")
        check(not path.is_symlink() and path.stat().st_size == record["size"] <= LIMIT)
        raw = path.read_bytes()
        check(sha256(raw).hexdigest() == record["sha256"], "Archive member changed")
        return raw

    return data["clips"], keys, load


def clocks(load):
    groups = {}
    for tag in sorted({a[0] for a in ANCHORS}):
        style = STYLES[tag]
        wanted = {i:(x, line) for k, i, x, line in ANCHORS if k == tag}
        for i, _, strip in bands(load(tag), style, max(wanted)+1):
            if i in wanted:
                groups.setdefault(style, []).append((strip, *wanted[i]))
    return {style:Clock(style[0], style[1], rows) for style, rows in groups.items()}


def intervals(records):
    """Partition by usable camera time, never interpolate or infer that smoke was visible.

    Discard the whole ambiguous run if two or more adjacent frames show the same time.
    A backward clock disqualifies the clip. Rows retain the original frame numbers.
    """
    times = []
    last_pts = None
    for n, (i, pts, stamp, offset) in enumerate(records):
        check(n == i and type(pts) is int and (last_pts is None or last_pts < pts))
        last_pts = pts
        if stamp is None:
            check(offset is None)
            times.append(None)
        else:
            at = datetime.fromisoformat(stamp)
            check(type(offset) is int and offset >= 0 and at.tzinfo is None)
            times.append(at)
    repeats = set()
    reversed_at = []
    gaps = []
    prior = None
    for i, at in enumerate(times):
        if at is None:
            continue
        if prior is not None:
            delta = at-times[prior]
            if delta.total_seconds() == 0:
                repeats.update((i, prior))
            if delta.total_seconds() < 0:
                reversed_at.append(i)
            if delta.total_seconds() > 60:
                gaps.append(i)
        prior = i
    spans = []
    start = None
    for i in range(len(times)+1):
        good = i < len(times) and times[i] is not None and i not in repeats
        if start is not None and (not good or i in gaps):
            if i-start >= 2:
                spans.append([start, i-1])
            start = None
        if good and start is None:
            start = i
    return dict(missing=times.count(None), ambiguous=len(repeats), regressions=reversed_at,
                gaps=gaps, spans=[] if reversed_at else spans)


def run(folder, out):
    private_folder(out)
    clips, keys, load = inputs(folder)
    readers = clocks(load)
    index = {}
    windows = {}
    for tag, style in STYLES.items():
        key = keys[tag]
        frames = []
        for i, pts, strip in bands(load(tag), style):
            reading = readers[style].read(strip) if style else None
            frames.append([i, pts, *reading] if reading else [i, pts, None, None])
        times = [f[2] for f in frames if f[2]]
        body = dict(source=clips[key]["sha256"], group=clips[key]["group"], frames=frames,
                    clock="local_display" if style else "unsupported", utc_offset=None)
        pin = freeze(out / (key + ".json"), body)
        windows[key] = dict(sha256=pin, **intervals(frames))
        index[key] = dict(sha256=pin, total=len(frames), read=len(times),
                          first=frames[0][2], last=frames[-1][2])
        print(tag, len(frames), len(times), frames[0][2], frames[-1][2], flush=True)
    freeze(out / "windows.json", dict(archive=SEAL, windows=windows, acceptance=False))
    freeze(out / "index.json", dict(archive=SEAL, clocks=index, field_evidence=False, blind_score=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    run(args.folder, args.out)

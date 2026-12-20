"""Reproduce three sealed ProjectX PTZ traces from device strips only.

Run as python -m scripts.fire_projectx_ptz --sealed DIR --clocks DIR --output DIR.
The printed coordinates do not determine geographic bearing or visible smoke.
"""

import argparse
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import re


from scripts.fire_blind_infer import check, digest, freeze
from scripts.fire_blind_server import private_folder
from scripts.fire_projectx_hold_clock import SEAL, STYLES, bands, inputs, intervals

INDEX = "7394884674e27a0a0c8c4572b4625c9c6aca806d08d334015c676024f80bfc42"
WINDOWS = "c5c9d71b146af6d2771e91aae2c7a81f405f57c417b8cf196e47d091bc9dd15a"
PTZ = "f7486638f33169205871ad5cea902e8b4af7689eb3d7424b0ce17f27c2026ff0"
# First X column and manually transcribed device text. No scene pixels.
SOURCES = {
    "35997027823c": ("Sliger", 158, "X:+7.90 Y:-0.69 Z:1.0"),
    "001977e5b013": ("Hyatt", 171, "X:-158.19 Y:-1.80 Z:1.0"),
    "1a1cef73a5ad": ("Holy", 237, "X:-135.05 Y:-0.65 Z:1.0"),
}
# Supplement digit coverage with selected timestamp cells of the same font.
DATES = {
    "Sliger": [(0, "2018/09/04 15:00:00.45")],
    "Hyatt": [(24, "2018/06/27 15:00:54.13")],
    "Holy": [
        (0, "2018/08/06 13:00:05.71"),
        (2, "2018/08/06 13:00:25.71"),
        (6, "2018/08/06 13:01:45.71"),
        (10, "2018/08/06 13:03:15.69"),
    ],
}
THRESHOLDS = (110, 150)
MAX_MISMATCH = 17
MIN_SEPARATION = 6
PATTERN = re.compile(
    r"^X:([+-]\d{1,3}\.\d{2}) Y:([+-]\d{1,2}\.\d{2}) Z:(\d{1,2}\.\d)(?: |$)"
)


def read(path, expected):
    check(path.is_file() and not path.is_symlink())
    raw = path.read_bytes()
    check(sha256(raw).hexdigest() == expected, "Clock record changed")
    return json.loads(raw)


def cells(pixels):
    return pixels.reshape(16, -1, 13).transpose(1, 0, 2).reshape(-1, 208)


def extract(raw, tag, clock):
    import numpy as np

    name, x, _ = SOURCES[tag]
    checks = dict(DATES[name])
    data = np.empty((len(clock), 25, 208), np.uint8)
    refs = {}
    count = 0
    for i, pts, strip in bands(raw, STYLES[tag]):
        check(
            i == count and i < len(clock) and clock[i][:2] == [i, pts],
            "Frame identity changed",
        )
        data[i] = cells(strip[:, x : x + 13 * 25])
        if i in checks:
            left = clock[i][3]
            check(left is not None and clock[i][2] is not None)
            refs[i] = cells(strip[:, left : left + 13 * 22])
        count += 1
    check(count == len(clock) and refs.keys() == checks.keys())
    return data, refs


def references(sets, tag):
    bank = []
    for key, (name, _, codes) in SOURCES.items():
        if STYLES[tag] != STYLES[key]:
            continue
        data, refs = sets[key]
        bank.extend(zip(codes, data[0][: len(codes)], strict=True))
        if name == "Holy":
            bank.extend([("+", data[47][2]), (":", data[71][20])])
        for j, text in DATES[name]:
            bank.extend(zip(text, refs[j], strict=True))
    return bank


def decode(data, bank, cut):
    import numpy as np

    """Nearest per-character Hamming distance. Reject ties and weak margins."""
    labels, refs = zip(*sorted(bank, key=lambda pair: pair[0]))
    glyphs = (np.array(refs) > cut).astype("float32")
    bits = (data.reshape(-1, 208) > cut).astype("float32")
    distances = (
        bits.sum(axis=1)[:, None] + glyphs.sum(axis=1)[None, :] - 2 * (bits @ glyphs.T)
    )
    tokens, starts = np.unique(labels, return_index=True)
    best = np.minimum.reduceat(distances, starts, axis=1)
    two = np.partition(best, 1, axis=1)[:, :2]
    good = (two[:, 0] <= MAX_MISMATCH) & (two[:, 1] - two[:, 0] >= MIN_SEPARATION)
    chars = np.where(good, tokens[best.argmin(axis=1)], "?")
    return ["".join(row) for row in chars.reshape(-1, data.shape[1])]


def parse(text):
    match = PATTERN.match(text)
    if not match:
        return None
    x, y, z = map(float, match.groups())
    if abs(x) <= 360 and abs(y) <= 90 and 1 <= z <= 99:
        return x, y, z
    return None


def readings(sets, tag):
    data, _ = sets[tag]
    bank = references(sets, tag)
    a, b = [decode(data, bank, cut) for cut in THRESHOLDS]
    return [
        parse(v) if v.split(" ", 3)[:3] == w.split(" ", 3)[:3] else None
        for v, w in zip(a, b, strict=True)
    ]


def segments(values, time_spans):
    """Inclusive zero-based ranges. Never bridge uncertainty or a clock break."""
    spans = []
    for left, right in time_spans:
        check(0 <= left < right < len(values))
        start = left
        for index in range(left + 1, right + 2):
            if index > right or values[index] != values[start]:
                if values[start] is not None and start + 1 < index:
                    spans.append([start, index - 1])
                start = index
    return spans


def delta(t1, t2):
    return round(
        1000 * (datetime.fromisoformat(t2) - datetime.fromisoformat(t1)).total_seconds()
    )


def trace(tag, record, clock, pin, windows, sets):
    name, _, ref = SOURCES[tag]
    poses = readings(sets, tag)
    check(len(poses) == len(clock) and poses[0] == parse(ref))
    changes = [
        i
        for i in range(1, len(poses))
        if poses[i] and poses[i - 1] and poses[i] != poses[i - 1]
    ]
    spans = segments(poses, windows)
    details = []
    for start, end in spans:
        first, last = clock[start][2], clock[end][2]
        steps = [delta(clock[j - 1][2], clock[j][2]) for j in range(start + 1, end + 1)]
        check(
            min(steps) > 0
            and max(steps) <= 60000
            and len(set(poses[start : end + 1])) == 1
        )
        details.append(
            dict(
                start=start,
                end=end,
                ptz=poses[start],
                first=first,
                last=last,
                duration_ms=delta(first, last),
                max_interval_ms=max(steps),
            )
        )
    return dict(
        name=name,
        source=record["sha256"],
        group=record["group"],
        clock_sha256=pin,
        frames=[[t[0], t[1], t[2], ptz] for t, ptz in zip(clock, poses, strict=True)],
        spans=spans,
        ptz_changes=changes,
        details=details,
        summary=dict(
            frames=len(poses),
            recognized=len(poses) - poses.count(None),
            changed=len(changes),
            timed_constant=sum(b - a + 1 for a, b in spans),
            at_least_minute=sum(r["duration_ms"] >= 60000 for r in details),
        ),
    )


def run(sealed, clocks, output):
    private_folder(clocks)
    target = output if output.suffix == ".json" else output / "ptz.json"
    target.parent.mkdir(mode=0o700, exist_ok=True)
    private_folder(target.parent)
    check(not target.is_symlink())
    clips, keys, load = inputs(sealed)
    index = read(clocks / "index.json", INDEX)
    windows = read(clocks / "windows.json", WINDOWS)
    check(index["archive"] == windows["archive"] == SEAL)
    sets, times = {}, {}
    for tag in SOURCES:
        key = keys[tag]
        pin = index["clocks"][key]["sha256"]
        obj = read(clocks / (key + ".json"), pin)
        check(
            obj["source"] == clips[key]["sha256"]
            and obj["group"] == clips[key]["group"]
        )
        times[tag] = obj["frames"]
        check(dict(sha256=pin, **intervals(times[tag])) == windows["windows"][key])
        sets[tag] = extract(load(tag), tag, times[tag])

    report = dict(
        seal=SEAL,
        index_sha256=INDEX,
        windows_sha256=WINDOWS,
        calibration=dict(
            thresholds=THRESHOLDS,
            maximum_mismatch=MAX_MISMATCH,
            minimum_separation=MIN_SEPARATION,
            field_coordinates="printed X/Y/Z, not georeferenced bearings",
            clock="camera display, time zone unverified",
        ),
        scene_labels=False,
        model_predictions=False,
        field_evidence=False,
        acceptance=False,
        clips={},
    )
    for tag in SOURCES:
        key = keys[tag]
        report["clips"][key] = trace(
            tag,
            clips[key],
            times[tag],
            index["clocks"][key]["sha256"],
            windows["windows"][key]["spans"],
            sets,
        )
    check(digest(report) == PTZ, "PTZ replay differs from sealed result")
    return freeze(target, report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sealed", type=Path, required=True)
    parser.add_argument("--clocks", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(run(args.sealed, args.clocks, args.output))

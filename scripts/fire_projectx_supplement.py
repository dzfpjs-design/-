"""Recover previously unreadable telemetry. Never infer smoke or an absolute time zone."""
from datetime import datetime
from itertools import islice
import json
import os
from pathlib import Path
import sys

from scripts.fire_archive_clips import read
from scripts.fire_blind_infer import check, digest, freeze
from scripts.fire_blind_server import private_folder
from scripts.fire_projectx_followup import ORIGINALS, load
from scripts.fire_projectx_followup_clock import CLOCKS, band, proof, strips
from scripts.fire_projectx_followup_views import REGISTRY, eligible
from scripts.fire_projectx_hold_clock import parse
from scripts.fire_projectx_ptz import parse as coordinates
from scripts.fire_projectx_views import CROP, RENDER, render, verify_spans

EXPOSURE = "0fe2923a17fdf0b32947c5a5f5a9b89b887aa79022c70b99d79ff6e0ac8335c8"
PLAN = "c32e90b2dda944344709d760cc60d527f50774274a73ee473cd9d80f2a4ec7c9"
# Keep directory and device names out of the reviewer interface.
ORDER = ("acee1c16f", "35a03551a", "ac33f28e8")


def unused(base, audit):
    """Use the original group exclusions and the same 60 s rule as the second cohort."""
    index = load(base / "核定时标/index.json", CLOCKS)["records"]
    seen = load(audit / "时标/overlap.json", EXPOSURE)
    omitted = {entry["group"] for entry in seen["clips"].values()}
    source = load(base / "跨库/matches.json", REGISTRY)
    cases = {row["group"]: row for row in source["records"]}
    keep = {}
    for key, ref in index.items():
        data = load(base / "核定时标" / (key + ".json"), ref["sha256"])
        group = data["group"]
        if group in omitted or seen["families"][group]["eligibility"] != "unknown":
            continue
        check(key in seen["families"][group]["members"])
        frames = data["frames"]
        options = [dict(first=frames[i][2], last=frames[j][2], start=i, end=j)
                   for i, j in ref["spans"]]
        spans = eligible(cases[group], options)
        if spans:
            check(not ref["regressions"] and data["utc_offset"] is None and not data["acceptance"])
            keep[key] = data, spans
    check(len(keep) == len(ORDER) and {k[:9] for k in keep} == set(ORDER))
    return sorted(keep.items(), key=lambda pair: ORDER.index(pair[0][:9]))


def screen(index, source, entry, start, end, cells):
    """Use the same luminance band as the original clock join, with no scene comparison."""
    import numpy as np

    width = entry["style"][0]
    frames = entry["frames"]
    baseline = None
    previous = None
    for n, (pts, pixels) in enumerate(islice(strips(source, False), end + 1)):
        if n < start:
            continue
        row = frames[n]
        stamp = datetime.fromisoformat(row[2])
        check(row[:2] == [n, pts] and (previous is None or 0 < (stamp-previous).total_seconds() <= 5))
        previous = stamp
        strip = band(pixels, entry["style"])
        left = row[-1]
        check(width*40 < left and left + width*22 <= strip.shape[1])
        prefix = strip[:, :width*40]
        if baseline is None:
            baseline = prefix.copy()
        # No digit may drift silently. At most 3 binary pixels differ over the
        # entire 40-cell line, plus a separate transcription on EVERY frame.
        for cut in (120, 130):
            check(np.count_nonzero((baseline > cut) != (prefix > cut)) <= 3,
                  "Unstable camera strip")
        proof(cells / f"{index}-{n}-ptz.png", prefix)
        proof(cells / f"{index}-{n}-time.png", strip[:, left:left + 22*width])
    check(previous and n == end)


def transcript(rows):
    result = {}
    for line in rows:
        key, text = json.loads(line)
        check(key not in result and Path(key).name == key)
        result[key] = text
    return result


def confirm(stamp, text, enlarged=None):
    # A second pass may resolve an unreadable cell but never replace a conflicting time.
    actual = parse(text)
    if actual is None:
        check(enlarged is not None and parse(enlarged) == stamp, "Unreadable display")
    else:
        check(actual == stamp and (enlarged is None or parse(enlarged) == stamp), "Conflicting display")


def position(line):
    station, _, suffix = line.partition(" ")
    pose = coordinates(suffix)
    check(station.startswith("Axis-") and pose, "Unconfirmed pose")
    return station, pose


def plan(base, audit, mode):
    cells = audit / "补读"
    cells.mkdir(mode=0o700, exist_ok=True)
    private_folder(cells)
    views = {}
    needed = set()
    if mode == "verify":
        texts = transcript((audit / "补读.txt").read_text().splitlines())
        extra = transcript((audit / "重读.txt").read_text().splitlines())
        check(set(extra) == {"重读.png"})
    for index, (key, (entry, spans)) in enumerate(unused(base, audit)):
        (a, b), = spans
        path = base / "时钟原片" / (key + ".mp4")
        check(not path.is_symlink())
        screen(index, read(path, entry["source"]), entry, a, b, cells)
        if mode == "extract":
            continue
        rows = [[n, pts, stamp, None] for n, pts, stamp, _ in entry["frames"]]
        baseline = None
        for n in range(a, b+1):
            time, label = f"{index}-{n}-time.png", f"{index}-{n}-ptz.png"
            needed.update((time, label))
            # In the frozen first read one decimal point was transcribed as a colon.
            confirm(rows[n][2], texts[time], extra["重读.png"] if time == "0-42-time.png" else None)
            station, pose = position(texts[label])
            if baseline is None:
                baseline = station, pose
            check((station, pose) == baseline, "Camera moved")
            rows[n][3] = pose
        verify_spans(rows, spans)
        views[key] = dict(source=entry["source"], group=entry["group"], spans=spans, frames=rows)
    if mode == "extract":
        from PIL import Image
        from io import BytesIO
        from scripts.fire_blind_server import publish
        stream = BytesIO()
        with Image.open(cells / "0-42-time.png") as image:
            image.resize((image.width*2, image.height*2), Image.Resampling.LANCZOS).save(stream, "PNG")
        target = audit / "重读.png"
        if not target.exists():
            publish(target, stream.getvalue())
        check(not target.is_symlink() and target.read_bytes() == stream.getvalue())
        return
    check(needed == texts.keys() and len(needed) == 486)
    check(len({v["group"] for v in views.values()}) == 2)
    selection = dict(clips=views, clocks=CLOCKS, registry=REGISTRY,
                     exposure=EXPOSURE, archive=ORIGINALS, training=False, field_evidence=False,
                     allow_model_access=False, acceptance=False)
    check(digest(selection) == PLAN, "Changed camera telemetry")
    print("plan", freeze(audit / "补录计划.json", selection))


def prepare(base, audit):
    selection = load(audit / "补录计划.json", PLAN)
    out = audit / "补充判读"
    out.mkdir(mode=0o700, exist_ok=True)
    private_folder(out)
    for key, entry in selection["clips"].items():
        folder = out / key
        folder.mkdir(mode=0o700, exist_ok=True)
        private_folder(folder)
        path = base / "时钟原片" / (key + ".mp4")
        check(not path.is_symlink())
        used = verify_spans(entry["frames"], entry["spans"])
        entry["jpeg"] = render(read(path, entry["source"]), entry["frames"], used, folder)
    data = dict(selection, plan=PLAN, crop=CROP, render=RENDER)
    from scripts.fire_projectx_review import SUPPLEMENT
    check(digest(data) == SUPPLEMENT, "Changed camera render")
    print("views", freeze(out / "views.json", data))


if __name__ == "__main__":
    os.umask(0o077)
    action, original, output = sys.argv[1:]
    check(action in ("extract", "verify", "prepare"))
    private_folder(Path(output))
    if action == "prepare":
        prepare(Path(original), Path(output))
    else:
        plan(Path(original), Path(output), action)

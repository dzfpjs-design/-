"""Offline clock screening for time-lapse camera footage. Never a label or score."""
import argparse
from datetime import date, datetime, timezone
from fractions import Fraction
import hashlib
import json
from pathlib import Path
import subprocess
from urllib.parse import unquote
from zoneinfo import ZoneInfo

from scripts import fire_incident_source as source, fire_incident_units as units
from scripts.fire_occurrence_source import digest, publish, verified_json
from scripts.fire_opened_crosscheck import opened

CATALOG = "7af2845a75f50ffdc6b16cfc29ecb2c4797e71fe2140e39cfb9f40cfb5a0fd94"
BATCHES = (
    (("2021-08-04", "2021-09-12", "2022-08-20"),
     "fa43af3da510c888c6209f7e14f3bd401757496140972fed7d34ffd773002262"),
    (("2024-07-07", "2024-07-22", "2025-08-20", "2025-08-22"),
     "b5a46daaa14fddd6304d877daa01332c32cdf5b111e48c0f7965c9d7bb365059"),
)
PACIFIC = ZoneInfo("America/Los_Angeles")
# Commons page, possible WFIGS record, county, first overlay (whole seconds).
# Even a unique name + county + date match cannot establish a fire identity.
FIRST = (
    (174177802, "2021-CAMEU-011886", "Mendocino", "axis-redwoodvalley", "2021-09-12 14:38:48"),
    (174178283, "2022-CANEU-022936", "Nevada", "axis-barrranch", "2022-08-20 14:38:53"),
    (174178319, "2021-CANEU-020628", "Placer", "axis-howellmtn1", "2021-08-04 15:13:51"),
    (174178003, "2024-CAPNF-000832", "Plumas", "axis-beckworth", "2024-07-22 13:30:35"),
    (174178735, "2024-CABDF-009908", "San Bernardino", "axis-sansevaine1", "2024-07-08 11:00:04"),
    (174178265, "2025-CALNU-015521", "Napa", "axis-pepperwoodpreserve1", "2025-08-21 15:14:29"),
    (174177271, "2025-CAAEU-025191", "El Dorado", "axis-mtaukum2", "2025-08-20 13:30:07"),
)
# Independent manual transcriptions of consecutive decoded frames, zero based.
# Repeated displayed seconds are not independent observations. Never interpolate.
CLOCKS = {
    174178003: (318, "143144 143144 143228 143228 143243 143258 143258 143313 "
               "143313 143328 143343 143343 143358 143358 143443 143443 "
               "143458 143513 143513 143528 143543 143543 143558 143558"),
    174177271: (243, "141331 141346 141346 141401 141401 141449 141449 141504 "
               "141504 141519 141519 141534 141534 141549 141549 141604 "
               "141604 141654 141654 141709 141709 141724 141724 141724"),
}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def regular(path):
    require(path.is_file() and path.resolve() == path.absolute(), "Missing or linked source")
    return path


def video(folder, page):
    info, = page["imageinfo"]
    name = unquote(info["url"].rsplit("/", 1)[-1])
    require(name == page["title"][5:].replace(" ", "_") and name.endswith(".ogg")
            and Path(name).name == name, "Title mismatch")
    path = regular(folder / name)
    data = path.read_bytes()
    require(len(data) == info["size"] and data.startswith(b"OggS")
            and hashlib.sha1(data, usedforsecurity=False).hexdigest() == info["sha1"],
            "Original changed")
    # Derive the frame index from the original, never trust an editable sidecar.
    result = json.loads(subprocess.check_output([
        "ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
        "stream=codec_name,width,height,r_frame_rate,time_base,duration:frame=pts",
        "-of", "json", str(path)
    ], timeout=90))
    require(result == json.loads(regular(path.with_suffix(".ogg.json")).read_bytes()),
            "Frame index changed")
    stream, = result["streams"]
    require((stream["codec_name"], stream["width"], stream["height"]) == ("theora", 640, 360),
            "Unexpected stream")
    ticks = [row["pts"] for row in result["frames"]]
    require(ticks and all(type(t) is int for t in ticks)
            and all(a < b for a, b in zip(ticks, ticks[1:])), "Invalid playback clock")
    return digest(data), ticks, Fraction(stream["time_base"])


def bracket(first, discovered, ticks, base, start, labels):
    stamps = [first.replace(hour=t.hour, minute=t.minute, second=t.second)
              for t in (datetime.strptime(s, "%H%M%S") for s in labels.split())]
    end = start + len(stamps) - 1
    require(0 <= start < end < len(ticks) and first <= stamps[0] and base > 0
            and all(a <= b for a, b in zip(stamps, stamps[1:])), "Clock discontinuity")
    pair = [(start+i, a, b) for i, (a, b) in enumerate(zip(stamps, stamps[1:]))
            if a < discovered < b]
    require(len(pair) == 1, "No unique interval around discovery")
    index, left, right = pair[0]
    return dict(first_frame=start, last_frame=end, displayed_seconds=len(set(stamps)),
                playback_seconds=round(float((ticks[end] - ticks[start])*base), 6),
                overlay_seconds=int((stamps[-1]-stamps[0]).total_seconds()),
                adjacent=[index, index+1], observed=[left.isoformat(), right.isoformat()],
                gap_seconds=int((right-left).total_seconds()))


def screen(folder, research):
    root = folder / "加州影像"
    catalog = verified_json(regular(root / "catalog.json"), CATALOG)
    records = []
    for dates, pin in BATCHES:
        spans = [(d, d + source.DAY*2) for d in map(date.fromisoformat, dates)]
        filename = source.sha(source.query(spans).encode()) + ".json"
        batch = verified_json(regular(folder / "同期火场" / filename), pin)
        records.extend(source.validate(batch, spans))
    ids, _, days = opened(research)
    results = []
    for page, number, county, station, stamp in FIRST:
        candidate = catalog[str(page)]
        title = candidate["title"][5:].split(" Fire ")[0].casefold()
        first = datetime.fromisoformat(stamp).replace(tzinfo=PACIFIC)
        row, = [r for r in records if r["UniqueFireIdentifier"] == number]
        discovered = datetime.fromtimestamp(row["FireDiscoveryDateTime"]/1000, timezone.utc)
        require(row["IsValid"] == 1 and row["POOCounty"] == county
                and row["IncidentName"].casefold() == title
                and (first.date() - discovered.astimezone(PACIFIC).date()).days in (0, 1),
                "Inconsistent candidate")
        key = units.canonical(row["IrwinID"])
        raw, ticks, base = video(root, candidate)
        window = bracket(first, discovered, ticks, base, *CLOCKS[page]) if page in CLOCKS else None
        day = first.astimezone(timezone.utc).date().isoformat()
        results.append(dict(page=page, sha256=raw, frames=len(ticks), camera=station,
                            first=first.isoformat(), candidate=number, complex=bool(row["CpxID"]),
                            discovered=discovered.isoformat(), clock_window=window,
                            known_id=key in ids, known_exact_camera_day=(station, day) in days))
    return dict(catalog=len(catalog), registry_rows=len(records), clips=results,
                identity_verified=False, training_overlap_cleared=False, first_smoke=None,
                acceptance=False, training=False, field_evidence=False, publish_model=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("research", type=Path)
    args = parser.parse_args()
    require(args.folder.resolve() == args.folder.absolute() and
            not args.folder.stat().st_mode & 0o077, "Private folder required")
    result = screen(args.folder, args.research)
    out = args.folder / "火场复核.json"
    require(not out.is_symlink(), "Linked output")
    publish(out, result)
    print(len(result["clips"]), sum(row["frames"] for row in result["clips"]),
          digest(out.read_bytes()))

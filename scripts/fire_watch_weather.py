"""Offline only. Pair archived HPWREN observations to opened FIgLib camera timelines.

Source and attribution: UC San Diego HPWREN, https://www.hpwren.ucsd.edu/cc.html
Use existing local files only. No acquisition, dispatch, threshold fitting or live API.
"""
import argparse
from bisect import bisect_right
from collections import Counter
from datetime import datetime
from hashlib import sha256
import json
import math
from pathlib import Path

from generic_agents.fire_fusion import project
from scripts.fire_occurrence_source import PACIFIC, verified_json
from scripts.fire_occurrence_views import PREDICTIONS, TIMELINE

# Match only identical published station codes. Neither nearest-site substitution nor
# similar-looking prefixes (e.g., BM/BMR) can establish co-location.
STATIONS = {"lp": "LP-WXT520", "om": "OM-WXT536"}
ARCHIVES = {
    "20170520_LP-WXT520_0R1_1.txt": "2a55329f147a50e03100867f914ca4be22fb7424f5894b9c578ef03665ded967",
    "20170520_LP-WXT520_0R2_1.txt": "904534e2a3f365b6d9e3d809db46f25eaece1804fc0be0d84d7770835b8ad5d8",
    "20170627_LP-WXT520_0R1_1.txt": "2c7b3500b8a78743e9c96f3c2504d1b844fc0602f67b1e95ccd4e70cbfec2b80",
    "20170627_LP-WXT520_0R2_1.txt": "8eb3e0c5a58e86343da4dedc08cb53e3d112b3f408d2b56b884f8fe5de1b19a8",
    "20180706_LP-WXT520_0R1_4.txt": "f3d8ff1de71cdef7fc20fb0bd7257d57a1a958b95ec2ae0f669434e2a4959797",
    "20180706_LP-WXT520_0R2_4.txt": "cb4b871a065d784f3b371bbd67f62ed7d9155d2e191ca44fa5ddd7c3a272a8c9",
    "20190717_LP-WXT520_0R1_4.txt": "75c57c493f68e3d45afa517328d679b23f196b379b23356b5d12ff934827f175",
    "20190717_LP-WXT520_0R2_4.txt": "b3e4d155b4942f6e0819cdf400d5ace576143c10867a491eb8c8fab1f633acef",
    "20190728_LP-WXT520_0R1_4.txt": "ecb684ad4eab60bafddf15efa9fd0b2ad3820d2b0eccc494f38b5a652fe70f2d",
    "20190728_LP-WXT520_0R2_4.txt": "466d772a2fc94af6b26b2fbca3d00a18e7dea8f18676c1e140569065003930d1",
    "20191006_LP-WXT520_0R1_4.txt": "ece7c847229f6744e0a9c239f78ecdc69d0ad22877155301c6c660f8196d6764",
    "20191006_LP-WXT520_0R2_4.txt": "711feb53c30238f2332ea0d43248de143e7210736d883178d1475581038eb4ec",
    "20200521_OM-WXT536_0R1_4.txt": "c1f1979f1970175d4cffdfab6502e5a2b944676c3f230bb69690a75ed51ace3a",
    "20200521_OM-WXT536_0R2_4.txt": "ec2e6191cc1bc0b3dcb8bbde04aa07096fd35af0deb81bdd633e234ffa797717",
}
CHANNELS = {"0R1": ("Sm", "M", 150, 5), "0R2": ("Ua", "P", 100, 20)}


def parse(raw, station, channel, revision):
    key, unit, limit, _ = CHANNELS[channel]
    prefix = f"HPWREN:{station}:{channel}:{revision}:0".encode()
    values = {}
    for line in raw.splitlines():
        fields = line.split(b"\t")
        if len(fields) != 4 or fields[1] != prefix or not fields[2].isdigit():
            continue
        stamp = int(fields[2])
        packet = fields[3].decode("ascii", errors="replace").split(",")
        if packet[0] != channel:
            continue
        found = [s.removeprefix(key + "=") for s in packet[1:] if s.startswith(key + "=")]
        value = None
        if len(found) == 1 and found[0].endswith(unit):
            try:
                number = float(found[0][:-1])
                if math.isfinite(number) and 0 <= number <= limit:
                    value = number
            except ValueError:
                pass
        # A bad packet or conflicting values at a timestamp invalidate that second.
        values[stamp] = value if values.get(stamp, value) == value else None
    return sorted(values), values


def at(samples, stamp, channel):
    times, values = samples
    i = bisect_right(times, stamp) - 1
    if i < 0 or stamp - times[i] > CHANNELS[channel][-1] or values[times[i]] is None:
        return None
    return values[times[i]], stamp - times[i]


def weather(streams, row):
    station = STATIONS.get(row["site"])
    stamp = row["stamp"]
    local = datetime.fromtimestamp(stamp, PACIFIC)
    pair = streams.get((local.strftime("%Y%m%d"), station))
    if not pair or set(pair) != set(CHANNELS):
        return None
    wind = at(pair["0R1"], stamp, "0R1")
    humidity = at(pair["0R2"], stamp, "0R2")
    if wind is None or humidity is None:
        return None
    attributes = dict(wind_m_s=wind[0], humidity_pct=humidity[0])
    facts = project("fire_weather", attributes, local)
    return dict(station=station, wind_age=wind[1], humidity_age=humidity[1],
                elevated=facts["elevated"], **attributes)


def compare(rows):
    # One pair per annotated camera sequence, at the first mark and ten minutes earlier.
    pairs = []
    for group in sorted({r["group"] for r in rows}):
        by_t = {r["t"]: r for r in rows if r["group"] == group}
        if 0 not in by_t or -600 not in by_t:
            continue
        first, prior = by_t[0], by_t[-600]
        if first["box_status"] != "annotated" or prior["box_status"] != "pre_onset":
            continue
        if not (first["weather"] and prior["weather"] and first["stamp"] - prior["stamp"] == 600):
            continue
        pairs.append(dict(group=group, before=prior["weather"]["elevated"],
                          onset=first["weather"]["elevated"], alarm=first["alarm"]))
    counts = Counter((p["before"], p["onset"]) for p in pairs)
    return dict(pairs=pairs, count=len(pairs), both=counts[True, True], onset_only=counts[False, True],
                before_only=counts[True, False], neither=counts[False, False])


def audit(root, archive):
    timeline = verified_json(root / "烟羽专用训练/history/timeline.json", TIMELINE)
    scores = verified_json(root / "远景烟羽解码训练-1218/baseline.json", PREDICTIONS)["scores"]["timeline"]
    streams = {}
    for filename, checksum in ARCHIVES.items():
        raw = (archive / filename).read_bytes()
        if sha256(raw).hexdigest() != checksum:
            raise ValueError(f"Archive changed: {filename}")
        day, station, channel, revision = filename[:-4].split("_")
        streams.setdefault((day, station), {})[channel] = parse(raw, station, channel, revision)
    rows = []
    for frame, score in zip(timeline, scores, strict=True):
        if frame["digest"] != score["digest"]:
            raise ValueError("Prediction is for a different frame")
        rows.append(dict(group=frame["group"], stamp=frame["stamp"], digest=frame["digest"],
                         t=frame["t"], box_status=frame["box_status"], weather=weather(streams, frame),
                         alarm=score["alarm"], weak=score["weak"], follow=score["follow"]))
    usable = [r for r in rows if r["weather"]]
    return dict(archives=ARCHIVES, timeline=TIMELINE, predictions=PREDICTIONS,
                frames=len(rows), matched=len(usable), comparison=compare(rows), rows=rows)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("research", type=Path)
    cli.add_argument("archive", type=Path)
    cli.add_argument("output", type=Path)
    args = cli.parse_args()
    result = audit(args.research, args.archive)
    with args.output.open("x", encoding="utf-8") as f:
        json.dump(result, f, sort_keys=True, ensure_ascii=False, allow_nan=False)
    print(result["matched"], "/", result["frames"], "paired frames")
    print({k: v for k, v in result["comparison"].items() if k != "pairs"})

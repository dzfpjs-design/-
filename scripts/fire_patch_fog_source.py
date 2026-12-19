"""Verify a fixed held-out GWFP clip list against the public GWFP v4 ZIP64 archive.

Never open a live feed. The downloaded ZIP tail is only a directory, not an
extractable archive. Movie bytes and derived features stay in the research folder.
"""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
import re
import struct
from urllib.error import URLError
from urllib.request import Request, urlopen
import zlib

from scripts.fire_feature_maps import checked, digest, seal, store
from scripts.fire_prior_cues import require
import time

CATALOG = "3fc96e66721c13b0988af18228f406e4a6b7c3b88f2667c313c0be4a0cb66c59"
FROZEN = "dcd6e593301f1dbd759449b4f05f1c2281ac04ae496ec54ce89425598dd5f9e9"
URL = "https://www.kaggle.com/api/v1/datasets/download/emadeldeenhamdan/wildfire?datasetVersionNumber=4"
STATIONS = dict(
    Buffalo_Bump="buff",
    Green_Peak="dwpgm",
    San_Clemente="sclm",
    San_Juan_Hills="sjh",
    Santiago_Peak="stgo",
)
MOVIE = re.compile(
    r"(202407\d{2})_Q([1-8])_(North|East|South|West)_(\w+?)_Mobotix_Color\.mp4"
)


def catalog(raw, locations=None):
    require(digest(raw) == CATALOG)
    clips = []
    pos = 0
    while raw[pos : pos + 4] == b"PK\x01\x02":
        crc, _, size, n, e, c = struct.unpack_from("<3I3H", raw, pos + 16)
        start = pos + 46
        name = raw[start : start + n].decode()
        if size == 0xFFFFFFFF:
            require(e >= 12 and raw[start + n : start + n + 2] == b"\x01\x00")
            size = struct.unpack_from("<Q", raw, start + n + 4)[0]
        if locations is not None and name.endswith(".mp4"):
            require(e >= 28 and struct.unpack_from("<H", raw, pos + 10)[0] == 8)
            length, offset = struct.unpack_from("<QQ", raw, start + n + 12)
            locations[(size, crc)] = (name, length, offset)
        clips.append((name, (size, crc)))
        pos = start + n + e + c
    require(
        len(clips) == 158216 and pos == 27217371 and raw[pos : pos + 4] == b"PK\x06\x06"
    )
    return clips


def select_pairs(clips):
    # Count over the whole archive, including assets outside the requested classes.
    seen = Counter(identity for _, identity in clips)
    by_camera = defaultdict(lambda: defaultdict(list))
    for path, identity in clips:
        match = MOVIE.fullmatch(path.split("/")[-1])
        if not match or seen[identity] != 1 or match[4] not in STATIONS:
            continue
        kind = (
            "fog"
            if "/Fog Videos/" in path
            else "control"
            if "/No Fire Videos/Stationary/" in path
            else None
        )
        if kind:
            camera = STATIONS[match[4]] + "-" + match[3][0].lower() + "-mobo-c"
            by_camera[camera][kind].append(
                dict(
                    camera=camera,
                    kind=kind,
                    day=match[1],
                    part=int(match[2]),
                    size=identity[0],
                    crc=identity[1],
                )
            )
    output = []
    for cam, groups in sorted(by_camera.items()):
        if not groups["fog"]:
            continue
        fog = min(groups["fog"], key=lambda r: (r["day"], r["part"]))
        choices = [r for r in groups["control"] if r["day"] != fog["day"]]
        if not choices:
            continue

        def preference(other):
            delta = (
                date.fromisoformat(fog["day"]) - date.fromisoformat(other["day"])
            ).days
            return (
                abs(fog["part"] - other["part"]),
                abs(delta),
                other["day"],
                other["part"],
            )

        output.append([fog, min(choices, key=preference)])
    return output


def validate(raw, row):
    require(
        len(raw) == row["size"]
        and zlib.crc32(raw) == row["crc"]
        and raw[4:8] == b"ftyp"
    )


def name(row):
    return "{day}_{camera}_Q{part}".format(**row)


def member(raw, expected_name, length, record):
    require(
        raw[:4] == b"PK\x03\x04"
        and len(raw) >= 30
        and struct.unpack_from("<H", raw, 8)[0] == 8
    )
    n, e = struct.unpack_from("<HH", raw, 26)
    require(raw[30 : 30 + n].decode() == expected_name)
    pos = 30 + n + e
    require(
        0 < length <= 180 * 1024**2
        and 0 < record["size"] <= 180 * 1024**2
        and pos + length <= len(raw)
    )
    inflater = zlib.decompressobj(-15)
    movie = inflater.decompress(raw[pos : pos + length], record["size"] + 1)
    require(inflater.eof and not inflater.unused_data and not inflater.unconsumed_tail)
    validate(movie, record)
    return movie


def acquire(dest, row, locations):
    file = dest / name(row) / "video.mp4"
    if file.exists():
        movie = file.read_bytes()
        validate(movie, row)
    else:
        original, length, offset = locations[(row["size"], row["crc"])]
        end = offset + length + 1023
        require(0 < length <= 180 * 1024**2 and 0 <= offset < end < 56491799051)
        req = Request(URL, headers={"Range": f"bytes={offset}-{end}"})
        for retry in range(3):
            try:
                with urlopen(req, timeout=75) as response:
                    require(
                        response.status == 206
                        and response.headers["Content-Range"]
                        == f"bytes {offset}-{end}/56491799051"
                    )
                    raw = response.read(end - offset + 2)
                require(len(raw) == end - offset + 1)
                movie = member(raw, original, length, row)
                break
            except (URLError, TimeoutError, ConnectionError):
                if retry == 2:
                    raise
                time.sleep(2**retry)
    return dict(item=row, video=store(file, movie))


def fetch_catalog(path, locations=None):
    if not path.exists():
        req = Request(URL, headers={"Range": "bytes=56464581582-56491799050"})
        with urlopen(req, timeout=50) as resp:
            require(
                resp.status == 206
                and resp.headers["Content-Range"]
                == "bytes 56464581582-56491799050/56491799051"
            )
            raw = resp.read(27217470)
        require(digest(raw) == CATALOG)
        store(path, raw)
    return catalog(checked(path, CATALOG), locations)


def run(folder):
    checked(folder / "frozen.json", FROZEN)
    locations = {}
    pairs = select_pairs(fetch_catalog(folder / "gwfp4-central.bin", locations))
    require(pairs)
    dest = folder / "fog"
    method = seal(
        dest / "protocol.json",
        dict(
            weights=FROZEN,
            catalog=CATALOG,
            pairs=pairs,
            source=digest(Path(__file__).read_bytes()),
        ),
    )
    print(method, len(pairs), flush=True)
    with ThreadPoolExecutor(3) as pool:
        result = []
        for row in pool.map(
            lambda item: acquire(dest, item, locations),
            [r for pair in pairs for r in pair],
        ):
            result.append(row)
            print(name(row["item"]), "verified", flush=True)
    require(len(result) == 2 * len(pairs))
    print("index", seal(dest / "index.json", dict(method=method, items=result)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    run(parser.parse_args().folder)

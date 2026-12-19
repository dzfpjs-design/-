"""Private, resumable acquisition for a frozen H09 cross-season comparison."""

import argparse
import csv
import io
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
import os
from tempfile import NamedTemporaryFile
import time
from urllib.request import urlopen
from urllib.error import HTTPError

from generic_agents.fire_hsd import _PROJECTION, MAX_COMPRESSED_BYTES
from scripts import fire_neighborhood_data as data
from scripts.fire_occurrence_source import digest, publish, verified_json
from scripts.fire_satellite_match import FIRMS, grid_cell

H09 = "https://noaa-himawari9.s3.amazonaws.com/AHI-L1b-FLDK"
YEARS = {2023: 32319634, 2024: 18232002}
PLAN = "517d15ddea24291cac7432baa5057e9ccdf69a882049f350bc9cf32cdec08bc8"
POLAR = {
    2023: "6d7e8ef3eb1b984c66d2604b80dd11e3364d4e500aaa82a72327e7b02bb77d63",
    2024: "95dd19c6d7a0a062a85cf2ec7efaa18862b8cd9d2d2d53d78275cf7c5b0f26cc",
}
SCENES = "8f86807714bcafaad5e667c2592f5199c24d3a6d3ca2c499f69a07e19986d51e"
SOURCES = "14d3997b34535c08fe29b4b7ab633f2152e6ebabb6ea7033091991a150fa2337"


def fetch(root, name, url, *, exact=None):
    target = root / name
    source = root / (name + ".source")
    if source.exists():
        raw = target.read_bytes()
        entry = dict(url=url, sha256=digest(raw), size=len(raw))
        publish(source, entry)
        if exact and len(raw) != exact:
            raise ValueError("Archive length changed")
        return entry["sha256"]
    limit = exact or MAX_COMPRESSED_BYTES
    for attempt in range(4):
        try:
            with urlopen(url, timeout=55) as resp:
                raw = resp.read(limit + 1)
                if (
                    resp.status != 200
                    or resp.url != url
                    or not 0 < len(raw) <= limit
                    or (exact and len(raw) != exact)
                ):
                    raise ValueError("Unexpected download response")
                if int(resp.headers.get("Content-Length", len(raw))) != len(raw):
                    raise ValueError("Short download")
                if exact is None and not raw.startswith(b"BZh"):
                    raise ValueError("Not an HSD compressed segment")
            break
        except (ValueError, OSError) as e:
            if isinstance(e, HTTPError) and e.code == 404 and not exact:
                return None
            if attempt == 3:
                raise
            time.sleep(2**attempt)
    with NamedTemporaryFile(dir=root, delete=False) as t:
        t.write(raw)
        t.flush()
        os.fsync(t.fileno())
    Path(t.name).replace(target)
    key = digest(raw)
    publish(source, dict(url=url, sha256=key, size=len(raw)))
    return key


def filename(year):
    return f"modis_{year}_Australia.csv"


def acquire_polar(root):
    path = root / "polar"
    path.mkdir(exist_ok=True, parents=True, mode=0o700)
    for year, size in YEARS.items():
        name = filename(year)
        key = fetch(path, name, f"{FIRMS}/MODIS/Australia/{name}", exact=size)
        print(year, key, flush=True)
        if POLAR and key != POLAR[year]:
            raise ValueError("MODIS vintage changed")


def inside(p, box=data.AREA):
    a, b, c, d = box
    return a <= p[0] <= b and c <= p[1] <= d


def draw(catalog):
    choices = defaultdict(list)
    for key, points in catalog.items():
        if any(
            inside(r["xy"]) and r["kind"] == 0 and r["confidence"] >= 30 for r in points
        ):
            choices[key[:7]].append(key)
    picked = set()

    def order(k):
        return digest(("ahi-capacity-v1/" + k).encode())

    for group in choices.values():
        days = set()
        for key in sorted(group, key=order):
            if key[:10] not in days:
                days.add(key[:10])
                picked.add(key)
            if len(days) == 4:
                break
    controls = {
        f"{year}-{month:02d}-14T1300"
        for year in YEARS
        for month in range(1, 13)
        if (year == 2023) == (month >= 7)
    }
    return [
        dict(key=k, positive=k in picked, fixed=k in controls)
        for k in sorted(picked | controls)
    ]


def slots(key):
    end = datetime.strptime(key, "%Y-%m-%dT%H%M").replace(tzinfo=timezone.utc)
    return [end - timedelta(minutes=m) for m in (20, 10, 0)]


def segment(stamp, band):
    name = f"HS_H09_{stamp:%Y%m%d_%H%M}_B{band:02d}_FLDK_R20_S0910.DAT.bz2"
    return name, f"{H09}/{stamp:%Y/%m/%d/%H%M}/{name}"


def required(scenes):
    return dict(segment(t, b) for r in scenes for t in slots(r["key"]) for b in (7, 13))


def manifest(root):
    rows = verified_json(root / "selection.json", SCENES)
    if rows["protocol"] != PLAN or rows["polar"] != {
        str(k): v for k, v in POLAR.items()
    }:
        raise ValueError("Unregistered sources")
    return rows["scenes"]


def download(root):
    path = root / "hsd"
    path.mkdir(mode=0o700, exist_ok=True)
    urls = required(manifest(root))
    frozen = {}
    with ThreadPoolExecutor(4) as pool:
        jobs = {k: pool.submit(fetch, path, k, url) for k, url in urls.items()}
        problems = []
        for i, (k, job) in enumerate(jobs.items(), 1):
            try:
                frozen[k] = job.result()
            except (ValueError, OSError) as e:
                problems.append(k)
                print(k, type(e).__name__, flush=True)
            if i % 12 == 0:
                print(i, len(jobs), "segments", len(problems), "errors", flush=True)
    if problems:
        raise ValueError("Incomplete transfer; repeat to resume")
    publish(root / "segments.json", frozen)
    stamp = digest((root / "segments.json").read_bytes())
    print(
        "segments", stamp, "absent", sum(v is None for v in frozen.values()), flush=True
    )
    if SOURCES and stamp != SOURCES:
        raise ValueError("HSD archive changed")


HEADER = "latitude,longitude,brightness,scan,track,acq_date,acq_time,satellite,instrument,confidence,version,bright_t31,frp,daynight,type"


def reference(rows):
    result = defaultdict(list)
    seen = set()
    for r in rows:
        if len(r) != 15 or r[7] not in {"Terra", "Aqua"} or r[8] != "MODIS":
            raise ValueError("Unknown FIRMS sensor or record")
        if not ("2023-07-01" <= r[5] < "2024-07-01" and "1130" <= r[6] < "1730"):
            continue
        lat, lon = map(float, r[:2])
        if not (-41 < lat < -32 and 145 < lon < 155):
            continue
        xy = grid_cell(_PROJECTION, lat, lon)
        if not (inside(xy) or inside(xy, data.WATER)):
            continue
        stamp = datetime.strptime(r[5] + r[6], "%Y-%m-%d%H%M").replace(
            tzinfo=timezone.utc
        )
        identity = (stamp, r[7], lat, lon)
        if identity in seen or not 0 <= int(r[9]) <= 100:
            raise ValueError("Ambiguous or invalid polar acquisition")
        seen.add(identity)
        m = (stamp.hour * 60 + stamp.minute - 3) // 10 * 10
        key = f"{r[5]}T{m // 60:02d}{m % 60:02d}"
        result[key].append(
            dict(
                xy=xy,
                platform=r[7],
                at=int(stamp.timestamp()),
                lat=lat,
                lon=lon,
                scan=float(r[3]),
                track=float(r[4]),
                confidence=int(r[9]),
                kind=int(r[14]),
                mw=float(r[12]),
            )
        )
    return result


def catalog(root):
    def raw():
        for y, pin in POLAR.items():
            payload = (root / "polar" / filename(y)).read_bytes()
            if digest(payload) != pin:
                raise ValueError("Changed polar source")
            rows = csv.reader(io.StringIO(payload.decode("ascii")))
            if next(rows) != HEADER.split(","):
                raise ValueError("Unknown archive version")
            yield from rows

    return reference(raw())


def choose(root):
    protocol = (
        Path(__file__).resolve().parents[1] / "docs" / "FIRE_H09_BUDGET_PROTOCOL.md"
    )
    if digest(protocol.read_bytes()) != PLAN:
        raise ValueError("Budget protocol changed")
    selection = draw(catalog(root))
    name = root / "selection.json"
    publish(name, dict(scenes=selection, protocol=PLAN, polar=POLAR))
    key = digest(name.read_bytes())
    print(key, "selected", len(selection), "segments", len(required(selection)))
    if SCENES and key != SCENES:
        raise ValueError("Draw changed")


if __name__ == "__main__":
    os.umask(0o077)
    operations = dict(polar=acquire_polar, draw=choose, hsd=download)
    p = argparse.ArgumentParser()
    p.add_argument("task", choices=operations)
    p.add_argument("directory", type=Path)
    args = p.parse_args()
    operations[args.task](args.directory)

"""Freeze public NSW perimeters and Australian VIIRS detections, independently of H09."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from scripts import fire_bushfire_sources as agency
from scripts import fire_h09_budget_data as satellite
from scripts.fire_occurrence_source import publish, verified_json

YEARS = (2023, 2024, 2025)
SEASONS = (202324, 202425, 202526)


def require(ok, message):
    if not ok:
        raise ValueError(message)


def directory(path):
    path = Path(path)
    path.mkdir(exist_ok=True, mode=0o700)
    require(not path.is_symlink() and path.is_dir() and not path.stat().st_mode & 0o077, "Private folder required")
    return path


def source(year):
    name = f"viirs-snpp_{year}_Australia.csv"
    return name, f"{satellite.FIRMS}/SUOMI_VIIRS_C2/Australia/{name}"


def polar(root, year):
    name, url = source(year)
    receipt = root/(name+".source")
    if receipt.exists():
        size = json.loads(receipt.read_bytes())["size"]
    else:
        with urlopen(Request(url, headers={"Range":"bytes=0-219"}), timeout=45) as reply:
            match = re.fullmatch(r"bytes 0-219/(\d+)", reply.getheader("Content-Range", ""))
            require(reply.status == 206 and reply.url == url and match, "Invalid FIRMS range")
            size = int(match.group(1))
    require(1000 < size < 300_000_000, "Invalid FIRMS size")
    return name, satellite.fetch(root, name, url, exact=size)


def listing(season):
    return agency.LAYERS["nsw"][0]+"/query?"+urlencode(
        dict(f="json", where=f"FireYear={season}", returnIdsOnly="true"))


def jobs(season, ids):
    for offset in range(0, len(ids), 40):
        chunk = ids[offset:offset+40]
        url = agency.LAYERS["nsw"][0]+"/query?"+urlencode(
            dict(f="geojson", objectIds=",".join(map(str, chunk)), outFields=agency.LAYERS["nsw"][2],
                 returnGeometry="true", outSR=4326, orderByFields="OBJECTID", geometryPrecision=7))
        yield f"{season}-{offset:04}.geojson", url, chunk


def files(root, season):
    name = f"{season}-ids.json"
    key = agency.fetch(root, "nsw", name, listing(season))
    ids = agency.members(verified_json(root/name, key))
    output = {name:key}
    for part, url, batch in jobs(season, ids):
        output[part] = agency.fetch(root, "nsw", part, url, batch)
    return output


def acquire(out):
    root = directory(out/"sources")
    with ThreadPoolExecutor(max_workers=3) as pool:
        scans = [pool.submit(polar, root, year) for year in YEARS]
        states = [pool.submit(files, root, season) for season in SEASONS]
        pins = dict(f.result() for f in scans)
        for item in states:
            pins.update(item.result())
    publish(out/"sources.json", pins)
    print("source count", len(pins), flush=True)


if __name__ == "__main__":
    os.umask(0o077)
    acquire(directory(sys.argv[1]))

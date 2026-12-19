"""Fetch published records only. No footage, model inputs, credentials or live alerts."""

import argparse
import hashlib
import json
import os
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen
from zoneinfo import ZoneInfo

from scripts.fire_incident_source import FIELDS, SERVICE
from scripts.fire_satellite_match import FIRMS

FOD = (
    "https://apps.fs.usda.gov/arcx/rest/services/EDW/EDW_FireOccurrenceCurrentEdition_01/MapServer/0/query"
)
COLUMNS = (
    "fod_id,fpa_id,source_system,nwcg_reporting_unit_id,local_incident_id,"
    "local_fire_report_id,ics_209_plus_incident_join_id,ics_209_plus_complex_join_id,"
    "complex_name,fire_name,fire_year,discovery_date,discovery_doy,discovery_time,"
    "latitude,longitude,fire_size,mtbs_id,state"
)
DATES = FIELDS + ",ContainmentDateTime,ControlDateTime"
PACIFIC = ZoneInfo("America/Los_Angeles")
LABELS = "1ced117d788988ccb80615f7409295b1cc27ad853eb0b64c7d11fb5ee29d7082"
VIEWS = "be40d9a902926dafbfda865b50ca21e63aa89170513a0baf9140d35dea4211ff"
GEO = "168bd373279625437e508ad39e67a37596b424366b260db4df5703b9fa87e6ca"
WFIGS = "cd6bb481f26b552fc45f42d4ab0e2531f538f2f7767dea1466ea041e4dd5b4e3"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def verified_json(path, expected):
    data = path.read_bytes()
    if digest(data) != expected:
        raise ValueError("Source changed: " + path.name)
    return json.loads(data)


def publish(path, obj):
    raw = (
        json.dumps(obj, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")) + "\n"
    ).encode()
    if path.exists():
        if path.read_bytes() != raw:
            raise ValueError("Frozen output changed: " + path.name)
        return
    temp = path.with_suffix(".tmp-" + str(os.getpid()))
    with temp.open("xb") as out:
        out.write(raw)
        out.flush()
        os.fsync(out.fileno())
    try:
        os.link(temp, path)
    finally:
        temp.unlink()


def periods(views):
    days = defaultdict(set)
    for v in views:
        for offset in (-21600, 0, 21600):
            when = datetime.fromtimestamp(v["onset"] + offset, PACIFIC)
            if 1992 <= when.year <= 2024:
                days[when.year].add(when.timetuple().tm_yday)
    for year, doys in sorted(days.items()):
        for i in range(0, len(doys), 12):
            yield year, sorted(doys)[i : i + 12]


def catalog(cameras, perimeters):
    views = verified_json(cameras / "WFIGS-geo/views.json", VIEWS)
    labels = verified_json(perimeters / "labels.json", LABELS)
    ids = sorted(x["record"]["irwinid"] for x in labels if x["usable"])
    if len(set(ids)) != len(ids) or len(ids) != 116:
        raise ValueError("Unexpected reference cohort")
    for year, doys in periods(views):
        where = f"state='CA' AND fire_year={year} AND discovery_doy IN (" + ",".join(map(str, doys)) + ")"
        yield (
            f"ca-{year}-{doys[0]:03}.json",
            FOD
            + "?"
            + urlencode(
                dict(
                    f="json", where=where, outFields=COLUMNS, orderByFields="fod_id", returnGeometry="false"
                )
            ),
        )
    for i in range(0, len(ids), 20):
        where = "IrwinID IN (" + ",".join("'{" + x + "}'" for x in ids[i : i + 20]) + ")"
        yield (
            f"dates-{i:03}.json",
            SERVICE
            + "?"
            + urlencode(
                dict(
                    f="json",
                    where=where,
                    outFields=DATES,
                    orderByFields="OBJECTID",
                    returnGeometry="true",
                    outSR="4326",
                )
            ),
        )
    for folder, platform in (("SUOMI_VIIRS_C2", "viirs-snpp"), ("MODIS", "modis")):
        for year in (2023, 2024, 2025):
            name = f"{platform}_{year}_United_States.csv"
            yield name, f"{FIRMS}/{folder}/United_States/{name}"


def features(raw, fields):
    data = json.loads(raw)
    if "error" in data or data.get("exceededTransferLimit") or "features" not in data:
        raise ValueError("Missing or incomplete agency results")
    for item in data["features"]:
        if set(item["attributes"]) != set(fields.split(",")):
            raise ValueError("Unexpected agency columns")
    return data["features"]


def retrieve(root, name, url):
    path = root / name
    meta = root / (name + ".source")
    if meta.exists():
        record = json.loads(meta.read_bytes())
        if record["url"] != url or digest(path.read_bytes()) != record["sha256"]:
            raise ValueError("Inconsistent download: " + name)
        return record
    csv = name.endswith(".csv")
    limit = (100 if csv else 6) * 1024 * 1024
    for retry in range(4):
        try:
            with urlopen(url, timeout=70) as response:
                data = response.read(limit + 1)
                if (
                    response.status != 200
                    or response.url != url
                    or len(data) > limit
                    or len(data) != int(response.headers.get("Content-Length", len(data)))
                ):
                    raise ValueError("Incomplete response: " + name)
            if csv:
                if not data.startswith(b"latitude,longitude,") or not data.endswith(b"\n"):
                    raise ValueError("Unexpected FIRMS file")
            else:
                features(data, COLUMNS if name.startswith("ca-") else DATES)
            break
        except (OSError, ValueError) as exc:
            print(name, type(exc).__name__, str(exc)[:80], flush=True)
            if retry == 3:
                raise
            time.sleep(2**retry)
    tmp = root / (name + ".partial")
    tmp.write_bytes(data)
    tmp.replace(path)
    record = dict(url=url, sha256=digest(data), size=len(data))
    publish(meta, record)
    print(name, len(data), flush=True)
    return record


def download(root, cameras, perimeters):
    from concurrent.futures import ThreadPoolExecutor

    root.mkdir(parents=True, exist_ok=True)
    links = dict(catalog(cameras, perimeters))
    with ThreadPoolExecutor(3) as pool:
        jobs = {k: pool.submit(retrieve, root, k, v) for k, v in reversed(links.items())}
        publish(root / "sources.json", {k: f.result() for k, f in jobs.items()})
    print("Snapshot", digest((root / "sources.json").read_bytes()))


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    for arg in ("root", "cameras", "perimeters"):
        parser.add_argument(arg, type=Path)
    download(**vars(parser.parse_args()))

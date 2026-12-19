"""Reproducible 2019/20 agency perimeter snapshot for the *opened* AHI replay."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import time
from urllib.parse import urlencode
from urllib.request import urlopen

from scripts.fire_occurrence_source import digest, publish, verified_json

REGION = (146.5, -37.8, 150.5, -33.75)
LAYERS = {
    "nsw": (
        "https://mapprod3.environment.nsw.gov.au/arcgis/rest/services/Fire/NPWS_Fire_History/MapServer/0",
        "FireYear=201920",
        "OBJECTID,FireType,FireName,FireNo,FireYear,StartDate,EndDate,AreaHa",
    ),
    "vic": (
        "https://spatial.planning.vic.gov.au/gis/rest/services/fire_history/MapServer/0",
        "SEASON=2020",
        "OBJECTID,FIRETYPE,FIRE_NO,FIREKEY,START_DATE_INT,NAME,AREA_HA,UC_DATE,EVENT_ID,OPS_ID,SEASON",
    ),
}
MAX_BYTES = 25_000_000
PIN = "153916decf480cad6fce9c33ddce0a16a59b53b3bbfc183acb62b8eda43c2448"


def ids_url(state):
    root, season, _ = LAYERS[state]
    return (
        root
        + "/query?"
        + urlencode(
            dict(
                f="json",
                where=season,
                returnIdsOnly="true",
                geometry=",".join(map(str, REGION)),
                geometryType="esriGeometryEnvelope",
                inSR=4326,
                spatialRel="esriSpatialRelIntersects",
            )
        )
    )


def members(data):
    ids = data.get("objectIds") or []
    if (
        data.get("exceededTransferLimit")
        or "error" in data
        or data.get("objectIdFieldName") != "OBJECTID"
        or not ids
        or any(type(i) is not int for i in ids)
        or len(set(ids)) != len(ids)
    ):
        raise ValueError("Invalid feature list")
    return sorted(ids)


def parts(state, ids):
    root, _, columns = LAYERS[state]
    size = 10 if state == "nsw" else 80
    for i in range(0, len(ids), size):
        batch = ids[i : i + size]
        url = (
            root
            + "/query?"
            + urlencode(
                dict(
                    f="geojson",
                    objectIds=",".join(map(str, batch)),
                    outFields=columns,
                    returnGeometry="true",
                    outSR=4326,
                    orderByFields="OBJECTID",
                    geometryPrecision=7,
                )
            )
        )
        yield f"{state}-{i:04}.geojson", url, batch


def validate(data, state, batch):
    if batch is None:
        members(data)
        return
    features = data.get("features", [])
    if (
        "error" in data
        or data.get("exceededTransferLimit")
        or data.get("type") != "FeatureCollection"
        or sorted(f["properties"]["OBJECTID"] for f in features) != batch
    ):
        raise ValueError("Incomplete or repeated map feature")
    for f in features:
        if (
            set(f["properties"]) != set(LAYERS[state][2].split(","))
            or not f["geometry"]
        ):
            raise ValueError("Feature schema mismatch")


def fetch(root, state, name, url, batch=None):
    path = root / name
    receipt = root / (name + ".source")
    if receipt.exists():
        meta = json.loads(receipt.read_bytes())
        if meta["url"] != url:
            raise ValueError("Snapshot request changed")
        data = verified_json(path, meta["sha256"])
        validate(data, state, batch)
        return meta["sha256"]
    for attempt in range(4):
        try:
            with urlopen(url, timeout=65) as resp:
                raw = resp.read(MAX_BYTES + 1)
                if resp.status != 200 or resp.url != url or len(raw) > MAX_BYTES:
                    raise ValueError("Bad map response")
            validate(json.loads(raw), state, batch)
            break
        except (ValueError, OSError) as e:
            print(name, type(e).__name__, str(e)[:65], flush=True)
            if attempt == 3:
                raise
            time.sleep(2**attempt)
    temp = root / (name + ".part")
    temp.write_bytes(raw)
    temp.replace(path)
    publish(receipt, dict(sha256=digest(raw), url=url))
    print(name, len(raw), flush=True)
    return digest(raw)


def collect(root):
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    manifest = {}
    with ThreadPoolExecutor(3) as pool:
        for state in LAYERS:
            name = state + ".json"
            manifest[name] = fetch(root, state, name, ids_url(state))
            ids = members(verified_json(root / name, manifest[name]))
            jobs = {
                key: pool.submit(fetch, root, state, key, url, batch)
                for key, url, batch in parts(state, ids)
            }
            manifest.update({key: job.result() for key, job in jobs.items()})
    publish(root / "index.json", manifest)
    print(digest((root / "index.json").read_bytes()))


def records(root):
    manifest = verified_json(root / "index.json", PIN)
    for state in LAYERS:
        name = state + ".json"
        ids = members(verified_json(root / name, manifest.pop(name)))
        for key, _, batch in parts(state, ids):
            data = verified_json(root / key, manifest.pop(key))
            validate(data, state, batch)
            for f in data["features"]:
                yield state, f
    if manifest:
        raise ValueError("Extra map files")


if __name__ == "__main__":
    os.umask(0o077)
    p = argparse.ArgumentParser()
    p.add_argument("root", type=Path)
    collect(**vars(p.parse_args()))

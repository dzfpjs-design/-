"""Pinned 2023–24 NSW and Victoria fire perimeters, for post-scoring only."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
from urllib.parse import urlencode

from scripts import fire_bushfire_sources as source
from scripts.fire_occurrence_source import digest, publish, verified_json

REGION = (145.70, -40.20, 152.60, -32.65)
SEASONS = {"nsw": ("FireYear", 202324), "vic": ("SEASON", 2024)}
PIN = "fb1accd72315ee04554c20cbdb9b2f6211f68b95a7586e22983ad98ce142f4b9"


def ids_url(state):
    field, value = SEASONS[state]
    params = dict(
        f="json",
        where=f"{field}={value}",
        returnIdsOnly="true",
        geometry=",".join(map(str, REGION)),
        geometryType="esriGeometryEnvelope",
        inSR=4326,
        spatialRel="esriSpatialRelIntersects",
    )
    return source.LAYERS[state][0] + "/query?" + urlencode(params)


def read(root, state, key, url, expected, batch=None):
    receipt = json.loads((root / (key + ".source")).read_bytes())
    if receipt != {"url": url, "sha256": expected}:
        raise ValueError("Changed source receipt: " + key)
    data = verified_json(root / key, expected)
    source.validate(data, state, batch)
    if batch is None:
        return source.members(data)
    field, year = SEASONS[state]
    for f in data["features"]:
        shape = f["geometry"]
        if (
            f.get("type") != "Feature"
            or shape.get("type") not in ("Polygon", "MultiPolygon")
            or not shape.get("coordinates")
            or f["properties"][field] != year
        ):
            raise ValueError("Invalid perimeter or season: " + key)
    return data["features"]


def records(root):
    """Verify the manifest, receipts, exact membership and season before use."""
    root = Path(root)
    index = verified_json(root / "index.json", PIN)
    verified = []
    for state in SEASONS:
        key = state + ".json"
        ids = read(root, state, key, ids_url(state), index.pop(key))
        for key, url, batch in source.parts(state, ids):
            for feature in read(root, state, key, url, index.pop(key), batch):
                verified.append((state, feature))
    if index:
        raise ValueError("Unexpected layers in perimeter manifest")
    yield from verified


def collect(root):
    root = Path(root)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = root / "index.json"
    if not path.exists():
        index = {}
        with ThreadPoolExecutor(max_workers=3) as pool:
            for state in SEASONS:
                key = state + ".json"
                url = ids_url(state)
                index[key] = source.fetch(root, state, key, url)
                ids = read(root, state, key, url, index[key])
                jobs = {
                    name: pool.submit(source.fetch, root, state, name, link, batch)
                    for name, link, batch in source.parts(state, ids)
                }
                index.update({name: job.result() for name, job in jobs.items()})
        publish(path, index)
    fingerprint = digest(path.read_bytes())
    print(fingerprint, flush=True)
    counts = dict.fromkeys(SEASONS, 0)
    for state, _ in records(root):
        counts[state] += 1
    print(counts, flush=True)
    return fingerprint


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    collect(parser.parse_args().root)

"""Acquire exactly the frozen Australian fire/control panels, interruptibly and without scoring."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
import json
import os
import sys

from scripts.fire_nsw_archive import directory, require, satellite
from scripts.fire_occurrence_source import digest, publish, verified_json

PLAN = "6a0d81982cf260fc44d2a9185e3f06bb6b5b0a3b465ba164d78e98230290bfc3"
PARTS = {"development":(202324,), "later":(202425, 202526)}
OFFSETS = (-10, 0)


def samples(root, part):
    cases = verified_json(root/"plan.json", PLAN)["cases"]
    return [p for p in cases if p["season"] in PARTS[part]]


def band_file(slot, band, segment):
    require(segment in (8, 9) and band in (7, 13), "Unknown segment")
    code = f"_S{segment:02d}10."
    return tuple(v.replace("_S0910.", code) for v in satellite.segment(slot, band))


def requests(cases):
    return dict(band_file(datetime.fromisoformat(p["slot"])+timedelta(minutes=delta), band, p["segment"])
                for p in cases for delta in OFFSETS for band in (7,13))


def checked_files(root, part, expected):
    path = root/part
    pins = verified_json(path/"scans.json", expected)
    required = requests(samples(root,part))
    require(pins.keys() == required.keys(), "Incomplete scan plan")
    for name, url in required.items():
        image = path/name
        if pins[name] is None:
            require(not image.exists(), "Unfrozen replacement")
            continue
        meta = json.loads((path/(name+".source")).read_bytes())
        require(not image.is_symlink() and meta == dict(url=url,sha256=pins[name],size=image.stat().st_size)
                and digest(image.read_bytes()) == pins[name], "Scene proof mismatch")
    return pins


def acquire(root, part):
    urls = requests(samples(root,part))
    path = directory(root/part)
    require(not (path/"scans.json").exists(), "Archive already frozen")
    pins = {}
    errors = []
    with ThreadPoolExecutor(5) as pool:
        jobs = {pool.submit(satellite.fetch, path, name, url):name for name, url in sorted(urls.items())}
        for j, f in enumerate(as_completed(jobs), 1):
            name = jobs[f]
            try:
                pins[name] = f.result()
            except (OSError, ValueError) as exc:
                errors.append((name, type(exc).__name__))
            if j % 25 == 0 or j == len(urls):
                print(part, j, len(urls), 'missing', sum(v is None for v in pins.values()),
                      'errors', len(errors), flush=True)
    if errors:
        raise ValueError(errors[:2])
    publish(path/"scans.json", pins)
    print(part, digest((path/"scans.json").read_bytes()), flush=True)


if __name__ == "__main__":
    os.umask(0o077)
    acquire(directory(sys.argv[1]), sys.argv[2])

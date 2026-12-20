"""Offline follow-up of the two previously opened, queued January windows only."""
from collections import Counter
from hashlib import sha256
import json
import os
from pathlib import Path
import sys

from scripts import fire_ahi_night_revisit as initial

trial = initial.trial
QUEUE = "fcaf583ae8bfb2ccc65f95de78a74837d9f666aa6f9228cdc7569e1607cf3098"
WINDOWS = {
    "comparison_1": ("2020-01-01", ("1300", "1310"), 3),
    "comparison_2": ("2020-01-03", ("1250", "1300"), 7),
}
HASHES = {
    ("20200101", "1300"): (
        "249674625e28227e3370498b7ec11947429f80d80f80236c4ff09c9824adbadf",
        "aae684a8491ea8379e1034e7f0384765b5bde9f37c60167363ebea3c54fc2707"),
    ("20200101", "1310"): (
        "930095e46f32d0375ff8598bf226360817abec6c2a86314520404200f1dbda40",
        "3eae9916fc3de3b97bfe705c3bf5051a35740e9f3d88b2ac7d27cf19d520b072"),
    ("20200103", "1250"): (
        "ae7011e92056279847e7b624589241e88351f377f2c3ebadddfd9eb11772d679",
        "b1f4a0a6d32e6025ab6f65e50e3d1d1340abbbb6792fe216ca65abcc8aaade0e"),
    ("20200103", "1300"): (
        "d580da0a14a5ceb1b0cc4c1e9b40c4e9937f68b930a763babde9b0593f34e68b",
        "0371dc1f6060f23b2f4bafea812fe6b9bbf44d1b038886da7f9706e683a81293"),
}


def checked(path, digest):
    raw = path.read_bytes()
    trial.require(sha256(raw).hexdigest() == digest, f"Changed record: {path.name}")
    return json.loads(raw)


def source(day, slot, band):
    date = day.replace("-", "")
    name = f"HS_H08_{date}_{slot}_B{band:02}_FLDK_R20_S0910.DAT.bz2"
    url = f"{trial.groups.polar.AHI}/{day.replace('-', '/')}/{slot}/{name}"
    return dict(name=name, url=url, sha256=HASHES[date, slot][(7, 13).index(band)])


def requested(queue):
    plan = checked(queue / "night-queue.json", QUEUE)
    predictions = checked(queue / "night-predictions.json", initial.FORECAST)
    trial.require(plan["prediction"] == initial.FORECAST and
                  plan["source"] == sha256(Path(initial.__file__).read_bytes()).hexdigest())
    jobs = {}
    for key, (day, _, count) in WINDOWS.items():
        rows = predictions["snapshots"][key]["region"]
        frozen = plan["requests"][key]
        cells = {tuple(p) for stripe in frozen["region"] for p in stripe}
        stripes = [[list(pixel) for pixel in group] for group in initial.targets(rows)]
        trial.require(not frozen["ocean"] and len(cells) == count and stripes == frozen["region"])
        jobs[key] = [r for r in rows if (r["x"], r["y"]) in cells]
        trial.require(all(r["stamp"].startswith(day) for r in jobs[key]))
    return jobs


def follow(row, frames):
    outcome = initial.recover(row, frames)
    used = frames[:len(outcome["attempts"])]
    return dict(pixel=[row["x"], row["y"]], last_hot=row["previous_hot"],
                interrupted=row["stamp"], original_quality=row["status"],
                readings=used, **outcome)


def replay(scan_dir, key, rows):
    day, slots, _ = WINDOWS[key]
    box = next(c[5] for c in trial.cloud.CASES if c[:2] == (key, day))
    base, scans, _, missing = trial.groups.replay._cell_inputs(
        scan_dir, box, lambda slot, band: source(day, slot, band), slots, False)
    # Absent archives are a blocked replay, never an observation or a negative.
    if missing:
        raise FileNotFoundError(missing[0])
    trial.require(tuple(scans) == slots)
    return [follow(row, list(trial.groups._series(base, scans, row["x"], row["y"]).values()))
            for row in rows]


def run(queue, match, clouds, out):
    trial.require(out.is_dir() and not out.is_symlink() and not out.stat().st_mode & 0o077)
    jobs = requested(queue)
    flags = dict(acceptance=False, field_evidence=False)
    sources = [source(day, slot, band) for day, slots, _ in WINDOWS.values()
               for slot in slots for band in (7, 13)]
    plan = trial.archive.freeze(out / "requests.json", dict(
        queue=QUEUE, inputs=sources, jobs=jobs, **flags))
    observations = {k: replay(out / "scans", k, rows) for k, rows in jobs.items()}
    pin = trial.archive.freeze(out / "observations.json", dict(
        plan=plan, observations=observations, **flags))
    # The same historical fixed-source screen as in the December review.
    # Neither it nor the Terra labels can influence the frozen AHI observations.
    matrix = checked(clouds / "comparison.json", trial.groups.CLOUD_HASH)
    events = trial.groups._history(match, trial.groups._projection(match))
    results = {}
    for key, rows in observations.items():
        day = WINDOWS[key][0]
        repeated, fixed = trial.groups.recurrence(events, day)
        labels = {(r["x"], r["y"]) for r in matrix[key]["region"] if r["reference_count"]}
        details = [dict(pixel=r["pixel"], supported=tuple(r["pixel"]) in labels,
                        repeated=tuple(r["pixel"]) in repeated, fixed=tuple(r["pixel"]) in fixed,
                        status=r["status"], attempts=len(r["attempts"])) for r in rows]
        recovered = [r for r in details if r["status"] == "later_hot" and not r["fixed"]]
        results[key] = dict(date=day, cells=len(details), attempts=sum(r["attempts"] for r in details),
                            state=dict(Counter(r["status"] for r in details)),
                            later_by_scan=dict(Counter(r["attempts"] for r in recovered)),
                            supported_at_origin=sum(r["supported"] for r in details),
                            supported_with_later_heat=sum(r["supported"] for r in recovered),
                            repeated=sum(r["repeated"] for r in details),
                            fixed=sum(r["fixed"] for r in details), details=details)
    return trial.archive.freeze(out / "comparison-ext.json", dict(
        outcome=pin, results=results, **flags))


if __name__ == "__main__":
    os.umask(0o077)
    print(run(*map(Path, sys.argv[1:])))

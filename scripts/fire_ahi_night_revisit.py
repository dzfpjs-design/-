"""Consolidate night gap checks and verify later same-pixel recovery without backdating it."""

from collections import Counter
from hashlib import sha256
import json
import os
from pathlib import Path
import sys

from scripts import fire_ahi_night as trial

FORECAST = "9f99e0c68c1353989bf7548f0ddf1c336eec84de62307d79e523dc4658e8e77e"
FOLLOW = ("1310", "1320")


def targets(rows):
    """One shared next-scan read for all genuinely new coordinates in this window."""
    by_pixel = {(row["x"], row["y"]): row for row in rows}
    trial.require(len(by_pixel) == len(rows))
    requested = set()
    for pixel, row in by_pixel.items():
        if row["previous_hot"] is None or row["primary"] or row["spectral"]:
            continue
        trial.require(trial.when(row["previous_hot"]) < trial.when(row["stamp"]) and row["cloud"])
        requested.add((0, *pixel))
    return [[(x, y) for _, x, y in sorted(g)] for g in trial.groups.groups(requested)]


def recover(row, readings):
    """Return evidence from an actual later scan only. No future frames means no result."""
    stamp = trial.when(row["stamp"])
    attempts = []
    for reading in readings[:2]:
        current = trial.when(reading["observed_at"])
        if not 540 <= (current - stamp).total_seconds() <= 660:
            return dict(status="interrupted", attempts=attempts)
        attempts.append(reading["observed_at"])
        if reading["daylight"] != "night":
            return dict(status="illumination_change", attempts=attempts)
        if reading["anomaly"] is True and reading["quality"] == "usable":
            return dict(status="later_hot", attempts=attempts)
        stamp = current
    if len(attempts) < 2:
        state = "pending"
    elif all(r["quality"] == "usable" and r["anomaly"] is False for r in readings[:2]):
        state = "two_without_signal"
    else:
        state = "uncertain"
    return dict(status=state, attempts=attempts)


def run(directory, clouds, out):
    trial.require(not out.is_symlink() and not out.stat().st_mode & 0o077)
    raw = (out / "night-predictions.json").read_bytes()
    trial.require(sha256(raw).hexdigest() == FORECAST, "Night prediction digest mismatch")
    inputs = json.loads(raw)
    trial.require(not inputs["acceptance"] and not inputs["field_evidence"])
    snapshots = inputs["snapshots"]
    requests = {key: {area: targets(rows) for area, rows in scopes.items()}
                for key, scopes in snapshots.items()}
    job = trial.archive.freeze(out / "night-queue.json", dict(
        prediction=FORECAST, requests=requests, source=sha256(Path(__file__).read_bytes()).hexdigest(),
        acceptance=False, field_evidence=False))
    decisions = {}
    for key, day, _, _, _, box, _ in trial.cloud.CASES:
        trial.require(not requests[key]["ocean"])
        selected = {p for stripe in requests[key]["region"] for p in stripe}
        if key == "development":
            base, scans = trial.groups._read_scans(directory, day, FOLLOW, box)
            trial.require(tuple(scans) == FOLLOW)
        history = []
        for row in snapshots[key]["region"]:
            point = row["x"], row["y"]
            if point not in selected:
                continue
            frames = []
            if key == "development":
                series = trial.groups._series(base, scans, *point)
                frames = [series[slot] for slot in FOLLOW]
            history.append(dict(pixel=point, last_hot=row["previous_hot"], interrupted=row["stamp"],
                                **recover(row, frames)))
        trial.require(len(selected) == len(history))
        decisions[key] = history
    pin = trial.archive.freeze(out / "night-follow.json", dict(
        plan=job, decisions=decisions, acceptance=False, field_evidence=False))
    raw = (clouds / "comparison.json").read_bytes()
    trial.require(sha256(raw).hexdigest() == trial.groups.CLOUD_HASH)
    matrix = json.loads(raw)
    metrics = {}
    for key, history in decisions.items():
        labels = {(r["x"], r["y"]) for r in matrix[key]["region"] if r["reference_count"]}
        recovered = [r for r in history if r["status"] == "later_hot"]
        metrics[key] = dict(
            cells=len(history), spans=len(requests[key]["region"]),
            state=dict(Counter(r["status"] for r in history)),
            attempts=sum(len(r["attempts"]) for r in history),
            time_to_new_scan=dict(Counter(len(r["attempts"]) for r in recovered)),
            supported_at_origin=sum(r["pixel"] in labels for r in history),
            supported_with_later_heat=sum(r["pixel"] in labels for r in recovered))
    return trial.archive.freeze(out / "night-recovery.json", dict(
        outcome=pin, metrics=metrics, acceptance=False, field_evidence=False))


if __name__ == "__main__":
    os.umask(0o077)
    print(run(*map(Path, sys.argv[1:])))

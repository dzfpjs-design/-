"""Produce a sealed ledger from the original H08 development set and raw H09 only."""

import argparse
from concurrent.futures import ProcessPoolExecutor
from math import isclose
import os
from pathlib import Path

from generic_agents import fire_hsd as runtime
from generic_agents.fire_thermal import ThermalSample, assess_series
from scripts import fire_h09_budget_data as source
from scripts import fire_neighborhood_eval as prior
from scripts import fire_lagthermal_eval as clocks
from scripts.fire_neighborhood_eval import data, signal
from scripts.fire_occurrence_source import digest, publish, verified_json

MODEL = "35a4479a6bdb156651310e95dd80f77767d1b8f7cac385c37d32c276119a0869"
PREDICTIONS = "43cae5c2c0d9b963d1a078497a05ae407f5d5a4741a9510d4d758bd189149482"
SAT = "Himawari-9"


def train(archive, root):
    paths = tuple(
        archive / sub for sub in ("邻域评估", "交叉核验", "云量与对照", "弱热源实测")
    )
    if any(spec[0] >= "2020-01-08" for spec in data.DEV):
        raise ValueError("Unexpected development scenes")
    templates, history = prior.learn(paths)
    kernel = signal.template(list(templates.values()))
    recurrent = prior.recurrent(history, "2023-07-01")
    path = root / "baseline.json"
    publish(
        path,
        dict(
            days=sorted(templates), kernel=kernel.tolist(), recurrent=sorted(recurrent)
        ),
    )
    key = digest(path.read_bytes())
    print("frozen", key, len(templates), "dates")
    if MODEL and key != MODEL:
        raise ValueError("Development set drift")


def read(root, key, pins):
    # Validate the full-disk identity, source clock and calibration using the
    # actual workbench decoder. Cross-check the regional decoder on its halo.
    path = root / "hsd"
    times = source.slots(key)
    samples = {}
    inputs = {}
    for t in times:
        slot = t.strftime("%H%M")
        blobs = []
        for band in (7, 13):
            name, url = source.segment(t, band)
            blob = (path / name).read_bytes()
            if digest(blob) != pins[name]:
                raise ValueError("Archive segment drift")
            inputs[slot, band] = dict(name=name, url=url, sha256=pins[name])
            blobs.append(blob)
        samples[slot] = runtime.thermal_sample(*blobs, t, SAT, -36.0, 148.0)
    box = (data.AREA[0], data.WATER[1], data.AREA[2], data.AREA[3])
    base, scans, _, missing = data.prior.replay._cell_inputs(
        path, box, lambda t, b: inputs[t, b], tuple(samples), False
    )
    if missing or base.projection != runtime._PROJECTION or base.first != 4401:
        raise ValueError("Unexpected grid or section")
    clocks.validate(scans, (key[:10], SAT, tuple(samples)))
    for slot, probe in samples.items():
        stamps, grid = scans[slot]
        if any(
            abs((t - u).total_seconds()) > 0.001
            for t, u in zip(
                stamps[probe.pixel[1]],
                (probe.observed_at, probe.observed13_at),
                strict=True,
            )
        ):
            raise ValueError("Workstation and regional clocks diverged")
        for xy, expected in probe.grid.items():
            pair = grid.get(xy)
            if (pair is None) != (expected is None) or (
                expected
                and any(
                    not isclose(a, b, abs_tol=1e-6, rel_tol=0)
                    for a, b in zip(pair, expected, strict=True)
                )
            ):
                raise ValueError("Workstation and regional radiometry diverged")
    for y in range(data.AREA[2], data.AREA[3] + 1):
        stamps = [clock[y] for clock, _ in scans.values()]
        if any(abs((b - a).total_seconds()) > 60 for a, b in stamps) or any(
            abs((b[0] - a[0]).total_seconds() - 600) > 60
            for a, b in zip(stamps, stamps[1:])
        ):
            raise ValueError("Incompatible scan sequence")
    for x in (data.AREA[0], data.WATER[1]):
        for y in (data.AREA[2], data.AREA[3]):
            if readings(base, scans, (x, y))[-1]["daylight"] != "night":
                raise ValueError("Unexpected daylight")
    return base, scans


def expansion(scores, primary, old, recurring):
    guarded = {k: v for k, v in scores.items() if k not in recurring}
    original, fallback = prior.equal_budget(guarded, primary, old, "blend")
    if (
        len(original) != len(old)
        or len(set(original)) != len(old)
        or set(original) & primary
    ):
        raise ValueError("Original queue is inconsistent")
    # With a fallback or zero prior positions, the pre-filtered ranking alone
    # is insufficient. Keep the exact queue and its entire exclusion halo.
    extra = signal.pick(guarded, primary | set(original), 1, "blend")
    return dict(
        original=original,
        extra=extra,
        fallback=fallback,
        recurring=len(recurring.intersection(original)),
    )


def readings(base, scans, xy):
    lat, lon, radius = data.prior.replay._geometry(base, *xy)
    samples = [
        ThermalSample(
            satellite=SAT,
            pixel=xy,
            latitude=lat,
            longitude=lon,
            uncertainty_m=radius,
            grid=grid,
            observed_at=times[xy[1]][0],
            observed13_at=times[xy[1]][1],
            satellite_longitude=base.projection[0],
        )
        for times, grid in scans.values()
    ]
    return assess_series(samples)


def h09_baseline(base, scans, box):
    """Use JMA H09 metadata throughout, leaving the hash-pinned H08 implementation intact."""
    weak = data.prior.weak
    grids = [grid for _, grid in scans.values()]
    left, right, top, bottom = box
    active, candidates = {}, {}
    valid = 0
    for y in range(top, bottom + 1):
        for x in range(left, right + 1):
            xy = x, y
            pair = grids[-1].get(xy)
            if not weak._valid(pair):
                continue
            valid += 1
            sw, lw = pair
            features = weak.features(grids, x, y)
            if not features and not (sw >= 310 and sw - lw >= 10):
                continue
            row = readings(base, scans, xy)[-1]
            if row["anomaly"] is True:
                active[xy] = row["consecutive"]
            elif (
                features
                and row["daylight"] == "night"
                and row["quality"] in ("usable", "suspect")
            ):
                candidates[xy] = weak.rank(features)
    return active, weak.nominate(candidates, set(active), night=True), valid


def predict_one(root, key, pins, model):
    import numpy as np

    needed = source.required([dict(key=key)])
    missing = [k for k in needed if pins[k] is None]
    if missing:
        return dict(key=key, missing=missing)
    try:
        base, scans = read(root, key, pins)
    except runtime.SolarInterference:
        # Retain the complete denominator. Only the flagged inputs are
        # unavailable. A later clean scan still stands on its own in service.
        rejected = []
        for t in source.slots(key):
            for b in (7, 13):
                name, _ = source.segment(t, b)
                blob = (root / "hsd" / name).read_bytes()
                if digest(blob) != pins[name]:
                    raise ValueError("Archive segment drift")
                try:
                    runtime._band(blob, b, SAT, t, (3100, 4555))
                except runtime.SolarInterference:
                    rejected.append(name)
        if not rejected:
            raise ValueError("Solar quality mismatch")
        return dict(key=key, missing=rejected, reason="solar")
    stack = data.compose(scans)
    kernel = np.asarray(model["kernel"], dtype=np.float64)
    recurring = set(map(tuple, model["recurrent"]))
    result = dict(key=key, missing=[])
    for title, box in (("area", data.AREA), ("ocean", data.WATER)):
        primary, old, usable = h09_baseline(base, scans, box)
        scores = signal.candidates(stack, box, kernel)
        result[title] = dict(
            primary=sorted(primary),
            streaks=[primary[xy] for xy in sorted(primary)],
            valid=usable,
            **expansion(scores, set(primary), old, recurring),
        )
    times = scans[key[-4:]][0]
    result["clock"] = [
        times[y][0].isoformat() for y in range(data.AREA[2], data.AREA[3] + 1)
    ]
    return result


def checkpoint(root, key, pins, model):
    path = root / "blind" / (key + ".json")
    if not path.exists():
        publish(path, predict_one(root, key, pins, model))
    return digest(path.read_bytes())


def predict(root):
    scenes = source.manifest(root)
    pins = verified_json(root / "segments.json", source.SOURCES)
    if set(pins) != set(source.required(scenes)):
        raise ValueError("Segment manifest incomplete")
    model = verified_json(root / "baseline.json", MODEL)
    folder = root / "blind"
    folder.mkdir(exist_ok=True, mode=0o700)
    files = {}
    with ProcessPoolExecutor(max_workers=min(4, os.cpu_count() or 1)) as pool:
        futures = {
            s["key"]: pool.submit(checkpoint, root, s["key"], pins, model)
            for s in scenes
        }
        for key, job in futures.items():
            files[key] = job.result()
            print("completed", len(files), len(scenes), flush=True)
    path = folder / "manifest.json"
    publish(
        path,
        dict(
            plan=source.PLAN,
            selection=source.SCENES,
            sources=source.SOURCES,
            model=MODEL,
            files=files,
        ),
    )
    key = digest(path.read_bytes())
    print("predictions", key)
    if PREDICTIONS and key != PREDICTIONS:
        raise ValueError("Predictions changed")


if __name__ == "__main__":
    os.umask(0o077)
    p = argparse.ArgumentParser()
    p.add_argument("directory", type=Path)
    p.add_argument("--train-from", type=Path)
    args = p.parse_args()
    if args.train_from:
        train(args.train_from, args.directory)
    else:
        predict(args.directory)

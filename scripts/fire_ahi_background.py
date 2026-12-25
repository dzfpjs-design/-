"""Test whether spectrally hot neighbours mask other hot cells. Open development replay only."""

from collections import Counter
from dataclasses import replace
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile

from generic_agents import fire_thermal as thermal
from scripts import fire_cluster_eval as clusters, fire_satellite_match as polar


# Exact overpasses with verified earlier comparisons. Exclude no-positive overpasses by design.
EXPECTED = {"Terra": (22, 0, 0), "N": (360, 180, 120), "Aqua": (314, 194, 134)}


def reconsider(sample, original):
    """Only an unresolved contextual test is eligible. Never reclassify masks or fixed overlaps."""
    if original["quality"] != "suspect" or "background_radius_px" not in original:
        return None
    stamp = thermal._utc(sample.observed_at)
    sun = thermal._illumination(sample, stamp)[-1]
    sw, lw = sample.grid[sample.pixel]
    delta_min = 10 + 10 * sun
    if sw < 310 + 25 * sun or sw - lw < delta_min:
        return None
    # Remove hot-spectrum neighbours without changing the original centre, minimum
    # support count, radius limit, daylight, or absolute/relative contrast tests.
    x, y = sample.pixel
    grid = {sample.pixel: (sw, lw)}
    for i in range(x - 10, x + 11):
        for j in range(y - 10, y + 11):
            pair = sample.grid.get((i, j))
            if thermal._valid(pair) and pair[0] - pair[1] < delta_min:
                grid[i, j] = pair
    return thermal.assess_series([replace(sample, grid=grid)])[0]


def trace(samples, fixed_sources=()):
    samples = list(samples)
    originals = thermal.assess_series(samples, fixed_sources=fixed_sources)
    previous, previous13, count, rows = None, None, 0, []
    for sample, original in zip(samples, originals, strict=True):
        extra = reconsider(sample, original)
        before = original["anomaly"] is True
        added = extra is not None and extra["anomaly"] is True
        stamp = thermal._utc(sample.observed_at)
        count = thermal.advance({"anomaly": before or added}, stamp, previous, count,
                                stamp13=sample.observed13_at, previous13=previous13)
        previous, previous13 = stamp, sample.observed13_at
        rows.append(dict(
            stamp=stamp.isoformat(), base=before, base_run=original["persistent"],
            added=added, combined_run=count >= 3, original=original["quality"],
            screened=extra["quality"] if extra else None,
            old_radius=original.get("background_radius_px"),
            new_radius=extra.get("background_radius_px") if extra else None,
        ))
    return rows


def masks(traces):
    initial = {k for k, v in traces.items() if v["base"]}
    persistent = {k for k, v in traces.items() if v["base_run"]}
    added = {k for k, v in traces.items() if v["added"]}
    combined = {k for k, v in traces.items() if v["combined_run"]}
    if not (persistent <= initial and persistent <= combined <= initial | added and not initial & added):
        raise ValueError("Original alerts changed")
    return dict(current=initial, with_screen=initial | added,
                continuous=persistent, screened_continuous=combined)


def scans(directory, day, box, slots):
    def source(slot, band):
        name = f"HS_H08_{day.replace('-', '')}_{slot}_B{band:02}_FLDK_R20_S0910.DAT.bz2"
        return dict(name=name, sha256=polar.DIGESTS[name])

    base, images, _, missing = polar.replay._cell_inputs(directory, box, source, sorted(slots), False)
    if missing or base is None or images.keys() != set(slots):
        raise FileNotFoundError("Missing archived AHI bands")
    return base, images


def predict(base, images, slots, box):
    if len(slots) != 3 or sorted(set(slots)) != list(slots):
        raise ValueError("Require three distinct ordered scans")
    prediction = {}
    for x in range(box[0], box[1] + 1):
        for y in range(box[2], box[3] + 1):
            lat, lon, radius = polar.replay._geometry(base, x, y)
            samples = [
                thermal.ThermalSample(
                    satellite="Himawari-8", pixel=(x, y), latitude=lat, longitude=lon,
                    observed_at=images[slot][0][y][0], observed13_at=images[slot][0][y][1],
                    grid=images[slot][1], satellite_longitude=base.projection[0], uncertainty_m=radius)
                for slot in slots
            ]
            prediction[x, y] = trace(samples)[-1]
    return prediction


def reference(directory, day, platform, first, last, box, base, stamps):
    prefix = "viirs-snpp" if platform == "N" else "modis"
    raw = polar._firms(directory, f"{prefix}_{day[:4]}_Australia.csv", False)
    cells, _ = polar.select(raw, day, platform, first, last, base.projection, box)
    return {p for p, points in cells.items()
            if max(abs((stamps[p[1]][0]-stamp).total_seconds()) for stamp, _ in points) <= polar.MAX_SECONDS}


def compare(prediction, truth):
    if not truth or not truth <= prediction.keys():
        raise ValueError("Reference outside inspected footprint")
    layers = masks(prediction)
    labels = {(0, *xy) for xy in truth}
    metrics = {}
    for name, pixels in layers.items():
        metrics[name] = dict(hits=len(pixels & truth), total=len(pixels),
                             patches=clusters.score(labels, {(0, *xy) for xy in pixels}))
    for start, end in (("current", "with_screen"), ("continuous", "screened_continuous")):
        gained = layers[end] - layers[start]
        metrics[end]["unconfirmed_additions"] = len(gained - truth)
    eligible = {k for k, v in prediction.items() if v["screened"] is not None}
    return dict(
        cells=len(truth), area=len(prediction), eligible=len(eligible),
        eligible_reference=len(truth & eligible), results=metrics,
        missing_after_screen=sum(prediction[k]["screened"] == "insufficient_background" for k in eligible),
        reference_quality=dict(Counter(prediction[k]["original"] for k in truth)),
        added_radius=dict(Counter(prediction[k]["new_radius"] for k in layers["with_screen"]-layers["current"])),
    )


def freeze(path, record):
    raw = json.dumps(record, separators=(",", ":"), sort_keys=True, allow_nan=False).encode()
    with NamedTemporaryFile(dir=path.parent) as tmp:
        tmp.write(raw)
        tmp.flush()
        os.fsync(tmp.fileno())
        try:
            os.link(tmp.name, path)
        except FileExistsError:
            if path.is_symlink() or path.read_bytes() != raw:
                raise ValueError("Frozen output changed") from None
    return sha256(raw).hexdigest()


def run(directory, out):
    out.mkdir(mode=0o700, exist_ok=True, parents=True)
    if out.is_symlink() or out.stat().st_mode & 0o077:
        raise ValueError("Require a private output directory")
    forecasts, inputs, cases = {}, {}, {}
    for day, box, passes in polar.CASES:
        selected = [spec for spec in passes if day == "2020-01-04" or spec[0] == "Terra"]
        slots = sorted({s for *_, group in selected for s in group})
        base, images = scans(directory, day, box, slots)
        for platform, first, last, group in selected:
            forecasts[platform] = predict(base, images, group, box)
            inputs[platform] = (day, platform, first, last, box, base, images[group[-1]][0])
            cases[platform] = dict(day=day, slots=group, box=box,
                                   cells=[[x, y, row] for (x, y), row in forecasts[platform].items()])
    if forecasts.keys() != EXPECTED.keys():
        raise ValueError("Unexpected replay scope")
    sources = {Path(f).name: sha256(Path(f).read_bytes()).hexdigest()
               for f in (__file__, thermal.__file__, polar.__file__, polar.replay.__file__, clusters.__file__)}
    # Commit every decision including unconfirmed positions before opening the polar references.
    pin = freeze(out / "predictions.json", dict(cases=cases, sources=sources, acceptance=False, field_evidence=False))
    results = {}
    for key, predictions in forecasts.items():
        metrics = compare(predictions, reference(directory, *inputs[key]))
        values = metrics["results"]
        if (metrics["cells"], values["current"]["hits"], values["continuous"]["hits"]) != EXPECTED[key]:
            raise ValueError("Historical benchmark changed")
        results[key] = metrics
    return freeze(out / "evaluation.json", dict(prediction=pin, results=results, acceptance=False,
                                               field_evidence=False, independent_incidents=None))


if __name__ == "__main__":
    os.umask(0o077)
    print(run(*map(Path, sys.argv[1:])))

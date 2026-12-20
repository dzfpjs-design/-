"""Night-only retrospective sensitivity analysis on the previously opened H09 season.

Count extra checks at the same location. No network, live alerts or retraining.
This archive has no matched CMSK. Estimate the potential workload without a
cloud veto first; never infer clear skies from the absence of a mask.
"""

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import timedelta
from pathlib import Path

from scripts import fire_h09_budget_eval as prior
from scripts.fire_blind_infer import check, digest, freeze
from scripts.fire_projectx_clock import read

source = prior.source
process = prior.process
POLICY = dict(required=3, threshold=310, difference=10, version=1, cloud_filter=False)


def eligible(rows):
    """Require all other runtime tests to pass on three consecutive scans."""
    return len(rows) == POLICY["required"] and all(
        r["quality"] == "usable" and r["anomaly"] is False and r["daylight"] == "night"
        for r in rows
    )


def scan(base, scans, box):
    """Run the product decoder at the original grid positions, never a nearby maximum."""
    from generic_agents.fire_thermal import ThermalSample, assess_series
    from scripts.fire_h09_context import margins

    check(len(scans) == POLICY["required"])
    left, right, top, bottom = box
    found = []
    for y in range(top, bottom + 1):
        # Use actual scan-line times. Three entries can still hide a missing
        # scan, a repeated exposure or a reversed sequence.
        stamps = [clock[y][0] for clock, _ in scans.values()]
        check(all(abs(b - a - timedelta(minutes=10)) < timedelta(minutes=1)
                  for a, b in zip(stamps, stamps[1:])))
        for x in range(left, right + 1):
            xy = x, y
            values = [grid.get(xy) for _, grid in scans.values()]
            # Cheap necessary conditions only. Final decisions use the actual
            # unrounded measurements and the product's dynamic background.
            if not all(
                v and v[0] < POLICY["threshold"] and v[0] - v[1] >= POLICY["difference"]
                for v in values
            ):
                continue
            lat, lon, radius = source.data.prior.replay._geometry(base, x, y)
            samples = [
                ThermalSample(
                    process.SAT,
                    xy,
                    clock[y][0],
                    clock[y][1],
                    lat,
                    lon,
                    radius,
                    grid,
                    satellite_longitude=base.projection[0],
                )
                for clock, grid in scans.values()
            ]
            rows = assess_series(samples)
            if eligible(rows) and all(
                margins(s, r)["failed"] == ["bt07"]
                for s, r in zip(samples, rows, strict=True)
            ):
                found.append([x, y])
    return found


def calculate(args):
    root, key, pins = args
    try:
        base, scans = process.read(root, key, pins)
    except process.runtime.SolarInterference:
        return dict(key=key, solar=True)
    return dict(
        key=key,
        solar=False,
        area=scan(base, scans, source.data.AREA),
        ocean=scan(base, scans, source.data.WATER),
    )


def summarize(row, pred, points, box, part):
    primary = set(map(tuple, pred["primary"]))
    previous = set(map(tuple, pred["original"]))
    extra = set(map(tuple, row[part]))
    check(not primary & extra and all(source.inside(xy, box) for xy in extra))
    support = {
        p["xy"]
        for p in points
        if p["kind"] == 0 and p["confidence"] >= 30 and source.inside(p["xy"], box)
    }
    fixed = {p["xy"] for p in points if p["kind"] == 2 and source.inside(p["xy"], box)}
    review = extra - previous
    unmatched = {
        p
        for p in review
        if not any(
            max(abs(p[0] - q[0]), abs(p[1] - q[1])) <= 1 for q in primary | previous
        )
    }
    return dict(
        valid=pred["valid"],
        primary=len(primary),
        queue=len(previous),
        candidates=len(extra),
        overlap=len(extra & previous),
        new=len(review),
        new_supported=len(review & support),
        new_fixed=len(review & fixed),
        remote=len(unmatched),
        remote_supported=len(unmatched & support),
        reference=len(support),
        base_supported=len((primary | previous) & support),
    )


def run(root, output):
    output.mkdir(parents=True, exist_ok=True, mode=0o700)
    plan = source.manifest(root)
    segments = read(root / "segments.json", source.SOURCES)
    check(set(segments) == set(source.required(plan)) and all(segments.values()))
    recipe = digest(
        dict(
            policy=POLICY,
            manifest=source.SCENES,
            segments=source.SOURCES,
            code=prior.digest(Path(__file__).read_bytes()),
        )
    )
    folder = output / recipe
    folder.mkdir(exist_ok=True, mode=0o700)
    jobs = []
    rows = {}
    with ProcessPoolExecutor(max_workers=2) as pool:
        for scene in plan:
            key = scene["key"]
            path = folder / (key + ".json")
            if path.is_file() and path.with_suffix(".done").is_file():
                data = read(path, path.with_suffix(".done").read_text().strip())
                check(data["recipe"] == recipe and data["result"]["key"] == key)
                rows[key] = data["result"]
            else:
                jobs.append((key, path, pool.submit(calculate, (root, key, segments))))
        for key, path, job in jobs:
            result = job.result()
            check(result["key"] == key)
            pin = freeze(path, dict(recipe=recipe, result=result))
            with path.with_suffix(".done").open("x") as file:
                file.write(pin)
            rows[key] = result
            print(len(rows), len(plan), key, flush=True)
    check(len(rows) == len(plan) == 50)
    pin = freeze(folder / "predictions.json", rows)
    # Only after predictions are locked do we consult the independent overpasses.
    baseline = prior.sealed(root, plan)
    catalog = source.catalog(root)
    check(source.draw(catalog) == plan)
    scores = {}
    counts = Counter()
    tables = {}
    for scene in plan:
        key = scene["key"]
        group = "polar" if scene["positive"] else "scheduled"
        r = rows[key]
        old = baseline[key]
        check(r["solar"] == bool(old["missing"]))
        if r["solar"]:
            counts[group + "_solar"] += 1
            continue
        counts[group] += 1
        points = prior.filter_points(old, catalog.get(key, []))
        scores[key] = {}
        for part, box in (("area", source.data.AREA), ("ocean", source.data.WATER)):
            result = summarize(r, old[part], points, box, part)
            scores[key][part] = result
            tables.setdefault(group + "_" + part, Counter()).update(result)
    stats = dict(
        acceptance=False,
        field_evidence=False,
        blind=False,
        policy=POLICY,
        baseline=process.PREDICTIONS,
        recipe=recipe,
        predictions=pin,
        counts=counts,
        regions=tables,
        by_scene=scores,
    )
    print(freeze(output / "summary.json", stats), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    run(args.root, args.output)

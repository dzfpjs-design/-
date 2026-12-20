"""Offline H09 case study. FIRMS is polar support, never a fire/no-fire label.

Usage: PYTHONPATH=src python scripts/fire_h09_context.py ARCHIVE OUTPUT
ARCHIVE contains the already reviewed Australian S0910 segment pairs and
partial country files with their original *.json sidecars. No network or DB.
"""
import argparse
import csv
import json
import os
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from hashlib import sha256
from math import cos, hypot, radians
from pathlib import Path
from struct import unpack_from
from tempfile import TemporaryDirectory

from generic_agents import fire_hsd as hs
from generic_agents import fire_thermal as thermal

DAYS = {"2024-12-25": ("1540", 6), "2025-12-16": ("0630", 4)}
SOURCE_SHA = "a38e471047844a51e892c7ab157ce0fce4b29bdf4327a38e478280a53a82396c"
REFERENCE_SHA = "397ff7176729251b21edf3273f55b296c2bbc79dab27627466e5909a1ec3edcb"
PRESET_CONTROL = (1696, 4454)  # Nannup point chosen before this analysis
PREVIOUS = {"2024-12-25": {(2824, 4608)},
            "2025-12-16": {(1684, 4453), (1685, 4453), (1684, 4454)}}


def prepare(documents, name, obj, expected=None):
    data = (json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=1, allow_nan=False) + "\n").encode()
    key = sha256(data).hexdigest()
    if expected and key != expected:
        raise ValueError(f"Unexpected {name} digest: {key}")
    documents[name + ".json"] = data
    return key


def _same(path, data):
    if path.is_symlink() or not path.is_file() or path.read_bytes() != data:
        raise FileExistsError(f"Conflicting output: {path.name}")


def publish(folder, documents):
    """Preflight the entire set. Keep identical files and recover missing files only."""
    folder.mkdir(parents=True, exist_ok=True)
    missing = {}
    for name, data in documents.items():
        path = folder / name
        if path.exists() or path.is_symlink():
            _same(path, data)
        else:
            missing[name] = data
    if not missing:
        return
    with TemporaryDirectory(dir=folder) as tmp:
        for name, data in missing.items():
            (Path(tmp) / name).write_bytes(data)
        for name, data in missing.items():
            try:
                # Same volume, atomic create, no replacement on a concurrent replay.
                os.link(Path(tmp) / name, folder / name)
            except FileExistsError:
                _same(folder / name, data)


def checked(path, sources):
    blob = path.read_bytes()
    meta = json.loads(path.with_name(path.name + ".json").read_bytes())
    key = sha256(blob).hexdigest()
    if key != meta.get("sha256"):
        raise ValueError("Input checksum mismatch: " + path.name)
    record = {"sha256": key, "bytes": len(blob)}
    if sources.setdefault(path.name, record) != record:
        raise ValueError("Input changed since projection: " + path.name)
    return blob


def slots(day):
    start, count = DAYS[day]
    dt = datetime.strptime(day+start, "%Y-%m-%d%H%M").replace(tzinfo=timezone.utc)
    return [dt + timedelta(minutes=10*i) for i in range(count)]


def path_for(root, slot, band):
    return root / f"HS_H09_{slot:%Y%m%d_%H%M}_B{band:02}_FLDK_R20_S0910.DAT.bz2"


def clocks(root, day, sources):
    result = {}
    for slot in slots(day):
        for band in (7, 13):
            blob = checked(path_for(root, slot, band), sources)
            blocks, _ = hs._blocks(hs._expand(blob))
            first = unpack_from("<BBH", blocks[7])[-1]
            if first != 4401:
                raise ValueError("Expected segment 9")
            start, end = unpack_from("<HB16s16s4s2sHdddIIB3x32s128s", blocks[1])[7:9]
            result[slot, band] = [hs._clock(blocks[9], first, y, start, end)
                                  for y in range(4401, 4951)]
    return result


def rim_m(x, y, lat, lon):
    """Distance to the nearest projected cell edge on a local tangent plane."""
    def xy(dx, dy):
        a, b = hs._coordinates(x + dx, y + dy)
        return (6371000 * cos(radians(lat)) * radians(b-lon), 6371000 * radians(a-lat))

    corners = [xy(-.5, -.5), xy(-.5, .5), xy(.5, .5), xy(.5, -.5)]
    distances = []
    for (u, v), (w, z) in zip(corners, corners[1:] + corners[:1]):
        dx, dy = w-u, z-v
        t = min(1., max(0., -(dx*u + dy*v)/(dx*dx + dy*dy)))
        distances.append(hypot(u + t*dx, v + t*dy))
    return min(distances)


def polar(root, day, sources):
    for product in ("viirs-snpp", "modis"):
        file = root / f"{product}_{day[:4]}_Australia.csv.part"
        lines = checked(file, sources).decode("ascii").splitlines()
        if not lines[1].split(",")[5] < day < lines[-2].split(",")[5]:
            raise ValueError("Partial archive does not bracket study date")
        for n, values in enumerate(csv.reader(lines[1:-1]), 2):
            if len(values) != 15:
                raise ValueError("Invalid polar row")
            if values[5] != day:
                continue
            if (product, values[8], values[7]) not in {
                    ("viirs-snpp", "VIIRS", "N"), ("modis", "MODIS", "Terra"),
                    ("modis", "MODIS", "Aqua")}:
                raise ValueError("Unknown polar product")
            yield file.name, n, values


def nearest(times, clock, line, at):
    """FIRMS has minute timestamps. Compare both band clocks at this exact row."""
    slot = min(times, key=lambda t: (abs(clock[t, 7][line-4401] - at), t))
    b7, b13 = (clock[slot, band][line-4401] for band in (7, 13))
    if abs(b7-b13) > timedelta(seconds=60):
        raise ValueError("Incoherent H09 pair")
    if max(abs(b7-at), abs(b13-at)) > timedelta(seconds=360):
        return None
    return slot, b7, b13


def project(root, day, sources):
    """Select the closest row time before looking at either AHI temperature."""
    clock = clocks(root, day, sources)
    times = slots(day)
    rows, edges, any_record = [], [], set()
    seen = set()
    stats = Counter()
    for name, n, values in polar(root, day, sources):
        stats["all_day"] += 1
        lat, lon = map(float, values[:2])
        x, y = hs._pixel(lat, lon)
        any_record.add((x, y))
        if values[14] != "0" or (values[9] not in ("h", "n") if values[8] == "VIIRS"
                                 else not 30 <= int(values[9]) <= 100):
            continue
        stats["confidence_type0"] += 1
        if not 4401 <= y <= 4950:
            continue
        stats["in_segment"] += 1
        at = datetime.strptime(day+values[6], "%Y-%m-%d%H%M").replace(tzinfo=timezone.utc)
        match = nearest(times, clock, y, at)
        if match is None:
            continue
        slot, b7, b13 = match
        key = (at, values[7], lat, lon)
        if key in seen:
            raise ValueError("Repeated polar acquisition")
        seen.add(key)
        rows.append(dict(day=day, file=name, line=n, platform=values[7], at=at.isoformat(),
                         confidence=values[9], frp=float(values[12]), lat=lat, lon=lon, x=x, y=y,
                         slot=slot.isoformat(), b07=b7.isoformat(), b13=b13.isoformat(),
                         difference_s=round((b7-at).total_seconds(), 6)))
        scan, track = map(float, values[3:5])
        rim = rim_m(x, y, lat, lon)
        half = 500 * hypot(scan, track)
        edges.append(dict(file=name, line=n, x=x, y=y, scan_km=scan, track_km=track,
                          rim_m=round(rim, 2), half_diagonal_m=round(half, 2), near_edge=rim <= half))
    return dict(population=stats, points=rows), edges, any_record


def neighbors(x, y):
    return {(x+dx, y+dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1)}


def offsets(day, cells, any_record):
    """Same 0.3 degree easterly shift as Nannup. Never use these as no-fire labels."""
    controls = set()
    for x, y in cells:
        lat, lon = hs._coordinates(x, y)
        other = hs._pixel(lat, lon+.3)
        if 4401 <= other[1] <= 4950 and not neighbors(*other) & any_record:
            controls.add(other)
    if day == "2025-12-16" and not neighbors(*PRESET_CONTROL) & any_record:
        controls.add(PRESET_CONTROL)
    return controls

def margins(sample, report):
    if "background07_k" not in report:
        return None
    sun = thermal._illumination(sample, sample.observed_at)[3]
    limit = 310 + 25*sun
    delta_limit = 10 + 10*sun
    _, _, (mid, mad), (gap, gap_mad) = thermal._background(sample, limit)
    sw, lw = sample.grid[sample.pixel]
    cuts = dict(bt07=limit, delta=delta_limit, excess07=max(8., 3.5*mad),
                excess_delta=max(6., 3.5*gap_mad))
    actual = dict(bt07=sw, delta=sw-lw, excess07=sw-mid, excess_delta=sw-lw-gap)
    failed = [key for key, threshold in cuts.items() if actual[key] < threshold]
    if (not failed) != (report["anomaly"] is True):
        raise ValueError("Observed detector no longer matches diagnosis")
    return dict(spread07_k=round(mad, 3), spread_delta_k=round(gap_mad, 3),
                thresholds_k={k: round(v, 3) for k, v in cuts.items()},
                margins_k={k: round(actual[k]-v, 3) for k, v in cuts.items()}, failed=failed)


def profile(root, day, cells, controls, sources):
    """Only inspect neighbours for registration diagnostics, never credit them."""
    around = set().union(*(neighbors(*p) for p in cells))
    grid = sorted(around | controls)
    scans = defaultdict(list)
    for t in slots(day):
        pair = [checked(path_for(root, t, b), sources) for b in (7, 13)]
        for pixel in grid:
            lat, lon = hs._coordinates(*pixel)
            sample = hs.thermal_sample(*pair, t, "Himawari-9", lat, lon)
            if sample.pixel != pixel:
                raise ValueError("Failed inversion of grid cell")
            scans[pixel].append(sample)
    rows = []
    adjacent = defaultdict(set)
    for key, history in scans.items():
        for t, sample, report in zip(slots(day), history, thermal.assess_series(history), strict=True):
            if report["anomaly"] is True:
                adjacent[t.isoformat()].add(key)
            if key not in cells and key not in controls:
                continue
            rows.append(dict(x=key[0], y=key[1], role="polar" if key in cells else "offset",
                             slot=t.isoformat(), b13_at=sample.observed13_at.isoformat(),
                             margins=margins(sample, report), **report))
    for row in rows:
        cell = row["x"], row["y"]
        if cell in cells:
            row["neighbor_positive"] = sorted((neighbors(*cell)-{cell}) & adjacent[row["slot"]])
    return rows


def components(cells):
    remaining = set(cells)
    while remaining:
        current = [min(remaining)]
        remaining.remove(current[0])
        for pixel in current:
            near = neighbors(*pixel) & remaining
            current.extend(sorted(near))
            remaining -= near
        yield current


def stats(items):
    return dict(n=len(items), positive=sum(v["anomaly"] is True for v in items),
                no_signal=sum(v["anomaly"] is False for v in items),
                unresolved=sum(v["anomaly"] is None for v in items),
                persistent=sum(v["persistent"] for v in items))


def assess(day, refs, edges, history):
    by_key = {(v["x"], v["y"], v["slot"]): v for v in history}
    pairs = defaultdict(list)
    for p, edge in zip(refs, edges, strict=True):
        key = (p["x"], p["y"], p["slot"])
        if (p["b07"], p["b13"]) != (by_key[key]["observed_at"], by_key[key]["b13_at"]):
            raise ValueError("Observation times changed after screening")
        pairs[key].append((p, edge))
    cells = defaultdict(list)
    matches = []
    for (x, y, slot), points in sorted(pairs.items()):
        h = by_key[x, y, slot]
        platforms = sorted({p["platform"] for p, _ in points})
        gaps = [max(abs(datetime.fromisoformat(p[k]) - datetime.fromisoformat(p["at"]))
                    for k in ("b07", "b13")).total_seconds() for p, _ in points]
        m = dict(x=x, y=y, slot=slot, platforms=platforms, n_polar=len(points),
                 n_interior=sum(not e["near_edge"] for _, e in points),
                 min_gap_s=min(gaps), max_gap_s=max(gaps), quality=h["quality"],
                 anomaly=h["anomaly"], persistent=h["persistent"],
                 adjacent=bool(h["neighbor_positive"]), frp_mw=round(sum(p["frp"] for p, _ in points), 2),
                 failed=(h["margins"] or {}).get("failed"))
        matches.append(m)
        cells[x, y].append(m)
    groups = []
    dual = {}
    for xy, group in cells.items():
        if len({k for m in group for k in m["platforms"]}) >= 2:
            dual[xy] = group
    for group in components(cells):
        related = [m for xy in group for m in cells[xy]]
        groups.append(dict(pixels=group, prior_example=bool(PREVIOUS[day] & set(group)),
                           multi_platform_cells=len(set(dual) & set(group)), matches=stats(related),
                           points=sum(m["n_polar"] for m in related),
                           frp_mw=round(sum(m["frp_mw"] for m in related), 2)))
    misses = [v for v in matches if v["anomaly"] is False]
    with_both = [xy for xy, group in dual.items() if all(v["anomaly"] is False for v in group)]
    return dict(summary=stats(matches), day_cells=len(cells),
                dual_cells=len(dual), dual_same_frame=sum(len(v["platforms"]) > 1 for v in matches),
                dual_no_signal=sorted(with_both),
                dual_nonpositive=sorted(xy for xy, group in dual.items()
                                        if not any(v["anomaly"] is True for v in group)),
                windows_s={str(t): stats([v for v in matches if v["min_gap_s"] <= t])
                           for t in (60, 180, 300, 360)},
                by_platform={k: stats([v for v in matches if k in v["platforms"]])
                             for k in ("N", "Aqua", "Terra")},
                diagnosis=dict(no_signal_interior=sum(v["n_interior"] > 0 for v in misses),
                               no_signal_with_positive_neighbor=sum(v["adjacent"] for v in misses),
                               failed_counts=Counter(k for v in misses for k in (v["failed"] or []))),
                offsets=stats([h for h in history if h["role"] == "offset"]),
                groups=groups, matches=matches)


def run(root, output):
    root = Path(root)
    output = Path(output)
    if output.resolve() == root.resolve() or root.resolve() in output.resolve().parents:
        raise ValueError("Use a separate output directory")
    documents = {}
    sources, refs, edges, occupied = {}, {}, {}, {}
    for day in DAYS:
        refs[day], edges[day], occupied[day] = project(root, day, sources)
    prepare(documents, "sources", sources, SOURCE_SHA)
    prepare(documents, "reference", refs, REFERENCE_SHA)
    prepare(documents, "boundary", edges)
    profiles, result = {}, {}
    for day in DAYS:
        points = refs[day]["points"]
        cells = {(r["x"], r["y"]) for r in points}
        controls = offsets(day, cells, occupied[day])
        profiles[day] = profile(root, day, cells, controls, sources)
        result[day] = assess(day, points, edges[day], profiles[day])
    key = prepare(documents, "profiles", profiles)
    score = prepare(documents, "assessment", dict(reference=REFERENCE_SHA, sources=SOURCE_SHA,
                profiles=key, days=result, limits=["no_independent_cloud_mask", "no_true_negatives",
                "no_independent_incident_counts", "not_a_blind_sample", "no_fixed_source_register"]))
    publish(output, documents)
    return score


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    # Use the product decoder unchanged. Cache only the current pair of
    # decompressed byte buffers in this isolated CLI process.
    hs._expand = lru_cache(maxsize=2)(hs._expand)
    print(run(args.archive, args.output))

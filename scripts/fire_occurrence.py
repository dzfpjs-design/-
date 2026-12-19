"""Connect the frozen MTBS cohort to discovery clocks and in-perimeter overpasses.

This is a retrospective audit. Neither a final perimeter nor a satellite hotspot
is a ground-truth ignition location, a live alarm, or a smoke-onset label.
"""

import argparse
import csv
import hashlib
import json
import math
import os
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from scripts.fire_occurrence_source import (
    DATES,
    LABELS,
    catalog,
    digest,
    features,
    publish,
    verified_json,
)
from scripts.fire_occurrence_views import camera_report

INPUTS = "23f6bfb185326ec8e9c79cd728e33c86b72bd8fb76bd22cf515be8dee6049224"
SNAPSHOT = "8ab314749a1ebf5a9a1263251fbc4e854473a527c8d44f9545166835af4fc467"
END_FIELDS = ("ContainmentDateTime", "ControlDateTime", "FireOutDateTime")


def agency_records(source):
    result = {}
    identifiers = set()
    for i in range(0, 116, 20):
        for f in features((source / f"dates-{i:03}.json").read_bytes(), DATES):
            r = f["attributes"]
            key = r["IrwinID"].strip("{}").upper()
            uid = r["UniqueFireIdentifier"]
            if key in result or not uid or uid in identifiers:
                raise ValueError("Duplicate or absent incident identifier")
            identifiers.add(uid)
            geo = f["geometry"]
            result[key] = dict(r, mapped=dict(lat=geo["y"], lon=geo["x"]))
    return result


def interval(record, agency, scene):
    start = agency["FireDiscoveryDateTime"] / 1000
    day = datetime.fromtimestamp(start, timezone.utc).strftime("%Y%m%d")
    if (
        str(record["ig_date"]) != day
        or record["fire_type"] != "Wildfire"
        or agency["POOState"] != "US-" + record["fire_id"][:2]
        or agency["IsValid"] != 1
        or agency["IncidentTypeCategory"] != "WF"
        or record["irwinid"] != agency["IrwinID"].strip("{}").upper()
    ):
        raise ValueError("MTBS and WFIGS disagree")
    a, b = [datetime.fromisoformat(x["utc"]).timestamp() for x in scene["frames"]]
    if not a < start < b:
        raise ValueError("Reference scenes do not bracket discovery")
    ends = [agency[k] / 1000 for k in END_FIELDS if agency[k] is not None]
    if any(t <= start for t in ends):
        raise ValueError("Nonpositive discovery window")
    # Cap missing and long-running containment records, never infer an extinction time.
    end = min(start + 7 * 86400, b, *ends)
    reason = next(
        (k for k in END_FIELDS if agency[k] is not None and agency[k] / 1000 == end),
        "post_scene" if end == b else "week",
    )
    return dict(start=start, end=end, reported_end=min(ends, default=None), cutoff=reason)


def gap(point, polygon):
    """Distance to the *final* boundary, never a displacement correction."""
    if point is None:
        return None
    import pyproj
    import shapely

    lat, lon = point["lat"], point["lon"]
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("Invalid agency coordinates")
    origin = pyproj.CRS.from_proj4(f"+proj=aeqd +lat_0={lat} +lon_0={lon} +datum=WGS84 +units=m")
    project = pyproj.Transformer.from_crs("EPSG:4326", origin, always_xy=True)
    projected = shapely.transform(polygon, project.transform, interleaved=False)
    return math.ceil(projected.distance(shapely.Point(0, 0)))


def cohort(root, source):
    from shapely.geometry import shape

    agency = agency_records(source)
    scenes = {x["key"]: x for x in verified_json(root / "inputs.json", INPUTS)}
    labels = {x["record"]["map_id"]: x for x in verified_json(root / "labels.json", LABELS) if x["usable"]}
    polygons = {}
    cases = []
    for path in sorted(root.glob("boundary-*.geojson")):
        for f in json.loads(path.read_bytes())["features"]:
            p = f["properties"]
            token = p["map_id"]
            if token not in labels:
                continue
            x = labels[token]
            record = x["record"]
            if (
                hashlib.sha256(json.dumps(f, sort_keys=True).encode()).hexdigest() != x["source_sha256"]
                or token in polygons
                or any(record[k] != p[k] for k in ("fire_id", "irwinid"))
                or not x["unique"]
            ):
                raise ValueError("Official boundary changed")
            g = shape(f["geometry"])
            if g.is_empty or not g.is_valid or g.geom_type not in {"Polygon", "MultiPolygon"}:
                raise ValueError("Missing or invalid polygon")
            polygons[token] = g
    for token, x in labels.items():
        r = x["record"]
        a = agency.pop(r["irwinid"])
        coordinates = [a["InitialLatitude"], a["InitialLongitude"]]
        initial = None
        if None not in coordinates:
            lat, lon = coordinates
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                raise ValueError("Invalid reported coordinates")
            initial = dict(lat=lat, lon=lon)
        cases.append(
            dict(
                key=x["key"],
                map_id=token,
                fire_id=r["fire_id"],
                name=r["fire_name"],
                irwin=r["irwinid"],
                identifier=a["UniqueFireIdentifier"],
                parent=a["CpxID"],
                initial=initial,
                initial_gap=gap(initial, polygons[token]),
                mapped=a["mapped"],
                mapped_gap=gap(a["mapped"], polygons[token]),
                **interval(r, a, scenes[x["key"]]),
            )
        )
    if agency or len(cases) != 116 or set(polygons) != set(labels):
        raise ValueError("Missing agency links")
    return cases, [polygons[t] for t in labels]


def parse_point(row, year, viirs):
    if len(row) != 15:
        raise ValueError("FIRMS schema changed")
    lat, lon, _, scan, track, date, clock, sat, sensor, confidence, version, _, power, light, kind = row
    if (
        not re.fullmatch(year + r"-\d\d-\d\d", date)
        or not re.fullmatch(r"[0-2]\d[0-5]\d", clock)
        or clock > "2359"
        or light not in ("D", "N")
        or kind not in ("0", "1", "2", "3")
    ):
        raise ValueError("Invalid FIRMS record")
    if viirs:
        if (sat, sensor, version) != ("N", "VIIRS", "2") or confidence not in ("h", "n", "l"):
            raise ValueError("Invalid VIIRS version or quality")
        quality = confidence in ("h", "n")
    else:
        if (
            sensor != "MODIS"
            or sat not in ("Terra", "Aqua")
            or version != "61.03"
            or not 0 <= int(confidence) <= 100
        ):
            raise ValueError("Invalid MODIS version or quality")
        quality = int(confidence) >= 30
    lat, lon, scan, track, power = map(float, (lat, lon, scan, track, power))
    if not (
        -90 <= lat <= 90
        and -180 <= lon <= 180
        and 0 < scan <= 20
        and 0 < track <= 20
        and math.isfinite(power)
    ):
        raise ValueError("Invalid FIRMS location or size")
    return dict(
        day=date,
        hhmm=clock,
        satellite=sat,
        lat=lat,
        lon=lon,
        confidence=confidence,
        quality=quality,
        kind=kind,
        daylight=light,
        scan=scan,
        track=track,
        mw=power,
    )


def hotpoints(path, tree):
    import shapely

    viirs = path.name.startswith("viirs-")
    year = path.name.split("_")[1]
    with path.open(newline="", encoding="ascii") as file:
        reader = csv.reader(file)
        head = next(reader)
        bands = ("bright_ti4", "bright_ti5") if viirs else ("brightness", "bright_t31")
        expected = f"latitude,longitude,{bands[0]},scan,track,acq_date,acq_time,satellite,instrument,confidence,version,{bands[1]},frp,daynight,type"
        if head != expected.split(","):
            raise ValueError("Unexpected FIRMS fields")
        from itertools import islice

        while batch := list(islice(reader, 20000)):
            # Use point centres and exact polygon interiors, including holes.
            rows = [parse_point(r, year, viirs) for r in batch]
            hits = tree.query(shapely.points([(r["lon"], r["lat"]) for r in rows]), predicate="within")
            counts = Counter(hits[0])
            for j, i in zip(*hits):
                if counts[j] != 1:
                    raise ValueError("Hotspot in multiple perimeters")
                entry = rows[j]
                minute = datetime.strptime(entry["day"] + entry["hhmm"], "%Y-%m-%d%H%M")
                yield int(i), dict(entry, t=int(minute.replace(tzinfo=timezone.utc).timestamp()))


def replay(case, points):
    """Replay the application's advisory logic, never a write to the live system."""
    from types import SimpleNamespace

    from generic_agents.fire_fusion import combine, project, relate

    task = SimpleNamespace(created_at=datetime.fromtimestamp(case["start"], timezone.utc))
    result = {}
    for label, point in (("initial", case["initial"]), ("mapped", case["mapped"]), ("missing", None)):
        items = []
        for p in points:
            if p["t"] <= case["start"] + 900 < p["t"] + 60:
                continue  # No exact second for an acquisition straddling the cutoff.
            stamp = datetime.fromtimestamp(p["t"], timezone.utc)
            # The outer radius of the reported footprint is a replay assumption.
            radius = math.hypot(p["scan"], p["track"]) * 500
            facts = project(
                "thermal_anomaly",
                dict(
                    observed_at=stamp.isoformat(),
                    quality="usable",
                    latitude=p["lat"],
                    longitude=p["lon"],
                    uncertainty_m=radius,
                    anomaly=True,
                    consecutive=1,
                    persistent=False,
                ),
                stamp,
            )
            if not facts:
                raise ValueError("Unexpected satellite reading")
            item = dict(context=facts, observed_at=stamp.isoformat())
            relate(item, point, task)
            if item.get("context_alert") and (
                not point or p["t"] + 60 - case["start"] > 900 or p["t"] < case["start"] - 900
            ):
                raise ValueError("Unbound location or late reading used")
            items.append(item)
        decision = combine(items, [], None, has_location=bool(point))
        if decision and (decision["sources"] or decision["conflict"]):
            raise ValueError("Single overpasses must not corroborate each other")
        result[label] = sum(bool(i.get("context_alert")) for i in items)
    return result


def classify(case, points):
    # Do not count a partially overlapping, minute-resolution detection.
    eligible, previous, later, low, nuisance = [], [], [], [], []
    seen = set()
    for point in sorted(points, key=lambda p: (p["t"], p["satellite"], p["lat"], p["lon"])):
        key = point["t"], point["satellite"], point["lat"], point["lon"]
        if key in seen:
            raise ValueError("Repeated FIRMS pixel")
        seen.add(key)
        t = point["t"]
        if t < case["start"]:
            previous.append(point)
        elif t + 60 > case["end"]:
            later.append(point)
        elif point["kind"] != "0":
            nuisance.append(point)
        elif not point["quality"]:
            low.append(point)
        else:
            eligible.append(point)
    fixed = sum(p["kind"] == "2" for p in nuisance)
    # Separate exploratory lead window: only whole minutes *before* the
    # agency clock. No publication time is available in these annual files.
    prior = [
        p
        for p in previous
        if p["kind"] == "0" and p["quality"] and case["start"] - 900 <= p["t"] <= case["start"] - 60
    ]
    return dict(
        case,
        points=eligible,
        pre=len(previous),
        post=len(later),
        low=len(low),
        other=len(nuisance),
        fixed=fixed,
        prior=prior,
        prior_advisory=replay(case, prior),
        sources=sorted({p["satellite"] for p in eligible}),
        minutes=len({(p["satellite"], p["t"]) for p in eligible}),
        advisory=replay(case, eligible),
        onset_supported=any(p["t"] + 60 <= case["start"] + 900 for p in eligible),
    )


def summary(all_cases):
    def measure(rows):
        matches = [x for x in rows if x["points"]]
        return dict(
            total=len(rows),
            with_heat=len(matches),
            bounded=sum(x["reported_end"] is not None for x in matches),
            no_reported_end=sum(x["reported_end"] is None for x in matches),
            pixels=sum(len(x["points"]) for x in matches),
            first15=sum(x["onset_supported"] for x in matches),
            prior15=sum(bool(x["prior"]) for x in rows),
            prior_initial=sum(x["prior_advisory"]["initial"] > 0 for x in rows),
            first_day=sum(any(p["t"] + 60 <= x["start"] + 86400 for p in x["points"]) for x in matches),
            initial_in=sum(x["initial_gap"] == 0 for x in rows),
            mapped_in=sum(x["mapped_gap"] == 0 for x in rows),
            static=sum(x["fixed"] > 0 for x in rows),
            advisory={
                k: sum(x["advisory"][k] > 0 for x in matches) for k in ("initial", "mapped", "missing")
            },
            viirs=sum("N" in x["sources"] for x in matches),
            modis=sum(any(s != "N" for s in x["sources"]) for x in matches),
            both=sum("N" in x["sources"] and len(x["sources"]) > 1 for x in matches),
        )

    return dict(all=measure(all_cases), no_complex=measure([c for c in all_cases if not c["parent"]]))


def verify(research, source):
    stored = verified_json(source / "sources.json", SNAPSHOT)
    links = dict(catalog(research / "事故核对", research / "火场边界"))
    if stored.keys() != links.keys():
        raise ValueError("Missing source")
    for name, url in links.items():
        item = stored[name]
        if item["url"] != url or digest((source / name).read_bytes()) != item["sha256"]:
            raise ValueError("Changed source: " + name)
    return sorted(source / n for n in links if n.endswith(".csv"))


def run(research, root):
    from shapely import STRtree

    source = root / "source"
    files = verify(research, source)
    cases, polygons = cohort(research / "火场边界", source)
    tree = STRtree(polygons)
    points = defaultdict(list)
    for path in files:
        for idx, point in hotpoints(path, tree):
            points[idx].append(point)
    result = [classify(c, points[i]) for i, c in enumerate(cases)]
    view = camera_report(research, source)
    publish(
        root / "observations.json",
        dict(sources=SNAPSHOT, perimeters=LABELS, views=view, events=result, summary=summary(result)),
    )
    print(digest((root / "observations.json").read_bytes()), view["summary"], summary(result))


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    for arg in ("research", "root"):
        parser.add_argument(arg, type=Path)
    run(**vars(parser.parse_args()))

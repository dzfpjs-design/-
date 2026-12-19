"""Reconcile camera metadata without treating location compatibility as a label."""

import math
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone

from scripts.fire_incident_links import (
    canonical,
    distance_bearing,
    geometry,
    position,
    resolve,
)
from scripts.fire_occurrence_source import (
    COLUMNS,
    GEO,
    PACIFIC,
    VIEWS,
    WFIGS,
    features,
    periods,
    verified_json,
)

TIMELINE = "30151083a82e44134e73cecf99eca1b3d012410faa2de9ffc8d2d4199fa006cc"
PREDICTIONS = "68172cccf58592eb1f8d0207010a49648a57e1e0e92f060789c2be9783842c0e"


def local_times(record):
    # FOD uses local HHMM. Never guess the missing hour or collapse ambiguous DST.
    day = datetime.fromtimestamp(record["discovery_date"] / 1000, timezone.utc)
    if (
        day.timetuple().tm_yday != record["discovery_doy"]
        or day.year != record["fire_year"]
        or record["discovery_date"] % 86400000
    ):
        raise ValueError("Conflicting FOD dates")
    hhmm = record["discovery_time"]
    if not hhmm:
        return []
    if not re.fullmatch(r"(?:[01]\d|2[0-3])[0-5]\d", hhmm):
        raise ValueError("Invalid fire discovery time")
    wall = day.replace(tzinfo=None, hour=int(hhmm[:2]), minute=int(hhmm[2:]))
    times = []
    for fold in [0, 1]:
        stamp = int(wall.replace(tzinfo=PACIFIC, fold=fold).timestamp())
        if datetime.fromtimestamp(stamp, PACIFIC).replace(tzinfo=None) == wall:
            times.append(stamp)
    return sorted(set(times))


def index_fod(source, views):
    table = defaultdict(list)
    for year, days in periods(views):
        raw = (source / f"ca-{year}-{days[0]:03}.json").read_bytes()
        for item in features(raw, COLUMNS):
            r = item["attributes"]
            key = r["fire_year"], r["discovery_doy"]
            if (
                key[0] != year
                or key[1] not in days
                or r["state"] != "CA"
                or not r["fpa_id"]
                or not position(r["latitude"], r["longitude"])
            ):
                raise ValueError("Unexpected FOD row")
            table[key].append(dict(r, seconds=local_times(r)))
    rows = [row for batch in table.values() for row in batch]
    for key in ["fpa_id", "fod_id"]:
        if len({r[key] for r in rows}) != len(rows):
            raise ValueError("Repeated FOD identifier")
    return table


def compatible(view, camera, table):
    candidates = []
    dates = {datetime.fromtimestamp(view["onset"] + offset, PACIFIC).date() for offset in (-7200, 0, 7200)}
    if any(d.year > 2024 or d.year < 1992 for d in dates):
        return None
    for day in sorted(dates):
        for row in table.get((day.year, day.timetuple().tm_yday), []):
            geo = geometry(camera, dict(mapLatitude=row["latitude"], mapLongitude=row["longitude"]))
            if not geo["within"]:
                continue
            seconds = row["seconds"]
            if seconds and not any(
                t <= view["onset"] + 7200 and t + 60 > view["onset"] - 7200 for t in seconds
            ):
                continue
            candidates.append(row)
    return candidates


def audit(view, camera, table, agency):
    result = dict(
        group=view["group"],
        prior=view["status"],
        same_record_hint=False,
        exclusive_hint=False,
        candidates=[],
        unknown_times=[],
    )
    rows = compatible(view, camera, table)
    if rows is None:
        return dict(result, state="outside_years")
    if camera.get("match") != "published_view" or not camera.get("horizontal_view_deg"):
        return dict(result, state="no_view")
    known = [
        x
        for x in rows
        if len(x["seconds"]) == 1 and view["onset"] - 7200 <= x["seconds"][0] <= view["onset"] + 7200 - 60
    ]
    result.update(
        candidates=[x["fpa_id"] for x in known], unknown_times=[x["fpa_id"] for x in rows if x not in known]
    )
    result["state"] = "no_match" if not known else "one" if len(known) == 1 else "multiple"
    if result["unknown_times"]:
        result["state"] = "time_uncertain"
    name = canonical(view["fire"][9:])
    named = [x for x in known if name and canonical(x["fire_name"]) == name]
    if not view["linked"] or len(named) != 1:
        return result
    item = named[0]
    incident = agency[view["linked"]]
    if item["complex_name"] or item["ics_209_plus_complex_join_id"]:
        return result
    origin = position(incident["InitialLatitude"], incident["InitialLongitude"])
    mapped = position(incident["mapLatitude"], incident["mapLongitude"])
    loc = (item["latitude"], item["longitude"])
    distance = max(distance_bearing(p, loc)[0] for p in [origin, mapped] if p)
    delta = max(abs(incident["FireDiscoveryDateTime"] / 1000 - item["seconds"][0] - s) for s in (0, 60))
    same = distance <= 2 and delta <= 300
    alone = len([x for x in view["potential"] if x["candidate"]]) == len(rows) == 1
    return dict(
        result,
        match_fpa=item["fpa_id"],
        irwin=view["linked"],
        separation_km=round(distance, 3),
        seconds=delta,
        same_record_hint=same,
        exclusive_hint=same and alone,
    )


def direction(camera, box):
    if (
        camera["match"] != "published_view"
        or not 0 < camera["horizontal_view_deg"] < 180
        or not 0 <= camera["azimuth_deg"] < 360
        or not 0 <= box[0] < box[2] <= 1
        or not 0 <= box[1] < box[3] <= 1
    ):
        raise ValueError("Invalid camera or smoke box")
    half = math.radians(camera["horizontal_view_deg"] / 2)
    x = box[0] + box[2] - 1
    return (camera["azimuth_deg"] + math.degrees(math.atan(x * math.tan(half)))) % 360


def compare_candidate(camera, boxes, ignition):
    km, az = distance_bearing(
        (camera["latitude"], camera["longitude"]), (ignition["latitude"], ignition["longitude"])
    )
    errors = {k: round(abs((direction(camera, b) - az + 180) % 360 - 180), 2) for k, b in boxes.items()}
    return dict(
        id=ignition["fpa_id"],
        name=ignition["fire_name"],
        bearing=round(az, 2),
        km=round(km, 2),
        local=ignition["discovery_time"],
        errors=errors,
    )


def intersection_angle(a, b):
    """Acute angle between sight lines. Opposite bearings are also degenerate."""
    return abs((a - b + 90) % 180 - 90)


def check_pair(research, cameras, table):
    # Only the two previously reviewed camera views from this opened diagnostic timeline.
    timeline = verified_json(research / "烟羽专用训练/history/timeline.json", TIMELINE)
    scores = verified_json(research / "远景烟羽解码训练-1218/baseline.json", PREDICTIONS)
    selected = {}
    for camera in ["lp-s-mobo-c", "om-n-mobo-c"]:
        group = "20190529_94Fire_" + camera
        frames = [
            (x, y)
            for x, y in zip(timeline, scores["scores"]["timeline"], strict=True)
            if x["group"] == group
        ]
        if any(x["digest"] != y["digest"] for x, y in frames):
            raise ValueError("Unmatched prediction")
        first = min(x["stamp"] for x, y in frames if x["box"])
        alarm, cue = min((x["stamp"], y["cue"]) for x, y in frames if y["alarm"])
        boxes = dict(mark=next(x["box"] for x, y in frames if x["stamp"] == first), alarm=cue)
        cam = cameras[camera]
        rows = compatible(dict(onset=first), cam, table)
        score = next(y for x, y in frames if x["stamp"] == alarm)
        selected[camera] = dict(
            first=first,
            alarm=alarm,
            box=cue,
            digest=score["digest"],
            watch=score["watch"],
            directions={k: round(direction(cam, b), 2) for k, b in boxes.items()},
            candidates=[compare_candidate(cam, boxes, r) for r in rows],
        )
    angles = {
        k: round(intersection_angle(*(v["directions"][k] for v in selected.values())), 2)
        for k in ("mark", "alarm")
    }
    return dict(
        views=selected, intersection_angle=angles, position=None, incident_id=None, cross_view_latency=None
    )


def camera_report(research, source):
    directory = research / "事故核对"
    cameras = verified_json(directory / "hpwren-camera-geo.json", GEO)["by_view"]
    views = verified_json(directory / "WFIGS-geo/views.json", VIEWS)
    agency = verified_json(directory / "WFIGS-geo/wfigs.json", WFIGS)
    baseline = resolve(views, agency, cameras)
    lookup = {x["IrwinID"]: x for x in agency}
    table = index_fod(source, views)
    audits = [audit(x, cameras[x["view"]], table, lookup) for x in baseline]
    counts = Counter(r["match_fpa"] for r in audits if r["same_record_hint"])
    for r in audits:
        if r["same_record_hint"] and counts[r["match_fpa"]] != 1:
            r.update(same_record_hint=False, exclusive_hint=False)
    return dict(
        rows=sum(map(len, table.values())),
        views=audits,
        summary=dict(
            states=Counter(r["state"] for r in audits),
            hints=sum(r["same_record_hint"] for r in audits),
            exclusive=sum(r["exclusive_hint"] for r in audits),
        ),
        pair=check_pair(research, cameras, table),
    )

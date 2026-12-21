"""Select independent NSW overpasses before fetching or opening any AHI scene."""
from collections import Counter, defaultdict
import csv
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sys
from zoneinfo import ZoneInfo

from shapely import STRtree, make_valid
from shapely.geometry import Point, shape

from generic_agents.fire_hsd import _footprint, _coordinates, _pixel, segment_number
from scripts.fire_nsw_archive import (YEARS, SEASONS, agency, directory, jobs, listing, require,
                                     satellite, source)
from scripts.fire_occurrence_source import digest, publish, verified_json

INPUTS = "76adb145e3ae27560f73b8ca5fa3c51970975e5794d6f1b37f18cd3e2ef68aa3"
ZONE = ZoneInfo("Australia/Sydney")
UTC = timezone.utc
FIELDS = ("latitude,longitude,bright_ti4,scan,track,acq_date,acq_time,satellite,instrument,confidence,"
          "version,bright_ti5,frp,daynight,type").split(",")


def check_source(root, pins, name, url):
    path = root/name
    proof = json.loads((root/(name+".source")).read_bytes())
    require(proof['url'] == url and proof['sha256'] == pins[name] == digest(path.read_bytes()),
            "Invalid source: "+name)
    return path


def features(root, pins):
    seen = set()
    for season in SEASONS:
        name = f'{season}-ids.json'
        ids = agency.members(json.loads(check_source(root, pins, name, listing(season)).read_bytes()))
        for part, url, batch in jobs(season, ids):
            data = json.loads(check_source(root, pins, part, url).read_bytes())
            agency.validate(data, "nsw", batch)
            for feature in data["features"]:
                meta = feature["properties"]
                key = meta["OBJECTID"]
                require(key not in seen and meta['FireYear'] == season and meta['FireType'] in (1, 2),
                        "Unexpected state record")
                seen.add(key)
                geometry = shape(feature["geometry"])
                require(not geometry.is_empty and geometry.geom_type in ("Polygon","MultiPolygon"),
                        "Missing geometry")
                yield meta, geometry if geometry.is_valid else make_valid(geometry), not geometry.is_valid


def dates(row):
    def local(ms):
        return datetime.fromtimestamp(ms/1000, ZONE).date() if ms else None
    return local(row['StartDate']), local(row['EndDate'])


def slot_for(stamp):
    # NSW is scanned near minute 8 of a 10-minute slot. The actual B07/B13
    # line times are checked later. Never select a slot from its predictions.
    return stamp.replace(minute=stamp.minute//10*10, second=0, microsecond=0) - (
        timedelta(minutes=10) if stamp.minute % 10 < 3 else timedelta())


def detections(root, pins):
    for year in YEARS:
        name, url = source(year)
        with check_source(root, pins, name, url).open(newline='', encoding='ascii') as handle:
            records = csv.reader(handle)
            require(next(records) == FIELDS, "Unknown VIIRS schema")
            for index, row in enumerate(records, 2):
                lat, lon = float(row[0]), float(row[1])
                if not (-38.4 < lat < -27.5 and 140 < lon < 154.5):
                    continue
                require(len(row) == len(FIELDS) and row[7:9] == ['N','VIIRS'] and row[5][:4] == str(year)
                        and row[9] in ('h','l','n') and row[13] in ('N','D'), "Invalid polar row")
                stamp = datetime.fromisoformat(row[5]+'T'+row[6].zfill(4)+'+00:00')
                yield stamp, dict(lat=lat, lon=lon, year=year, line=index, polar=stamp.isoformat(),
                                  kind=row[14], confidence=row[9], daylight=row[13], frp=float(row[12]))


def candidates(rows, signals, known):
    metas, polygons, repaired = zip(*rows, strict=True)
    windows = [dates(r) for r in metas]
    tree = STRtree(polygons)
    ids = Counter(str(r['FireNo'] or '').strip().upper() for r in metas)
    all_points = defaultdict(list)
    candidates = defaultdict(list)
    skipped = Counter()
    for stamp, point in signals:
        day = stamp.astimezone(ZONE).date()
        loc = Point(point['lon'], point['lat'])
        all_points[day].append(loc)
        if point['kind'] != '0' or point['confidence'] not in ('n','h'):
            continue
        inside, close = [], []
        for index in tree.query(loc.buffer(.065).envelope):
            start, end = windows[index]
            poly = polygons[index]
            if (start and end and start <= day <= end and poly.contains(loc)):
                inside.append(index)
            if ((not start or start <= day+timedelta(days=1)) and (not end or end >= day-timedelta(days=1))
                    and poly.distance(loc) <= .065):
                close.append(index)
        if not inside:
            continue
        if len(close) != 1:
            skipped["near_another_perimeter"] += 1
            continue
        i, = inside
        meta = metas[i]
        key = str(meta['FireNo'] or '').strip().upper()
        name = str(meta['FireName'] or '').strip()
        if (not key or ids[key] != 1 or not name or re.search(r'complex|unnamed|unknown|multiple', name, re.I)):
            skipped["identity"] += 1
            continue
        slot = slot_for(stamp)
        if slot in known:
            skipped["previous_archive"] += 1
            continue
        pixel, center, radius = _footprint(point['lat'], point['lon'])
        start, end = windows[i]
        item = dict(point, id=key, name=name, season=meta['FireYear'], object_id=meta['OBJECTID'],
                    start=start.isoformat(), end=end.isoformat(), repaired=repaired[i], area_ha=meta['AreaHa'],
                    role='wildfire' if meta['FireType'] == 1 else 'prescribed',
                    pixel=list(pixel), slot=slot.isoformat(), segment=segment_number(point['lat'], point['lon']),
                    center_inside=polygons[i].contains(Point(*reversed(center))), radius_m=radius)
        candidates[key].append(item)
    return candidates, skipped, all_points, tree


def first_pass(groups):
    # The earliest eligible polar minute. Use a deterministic point, never
    # the brightest or a target selected because it was later detected.
    first = [min(g, key=lambda r:(r['polar'], r['line'])) for g in groups.values()]
    chosen = []
    for item in sorted(first, key=lambda r:(r['polar'],r['id'])):
        at = datetime.fromisoformat(item['polar'])
        if any((at-datetime.fromisoformat(p['polar'])) <= timedelta(days=7) and (
                item['name'].casefold() == p['name'].casefold()
                or max(abs(x-y) for x,y in zip(item['pixel'], p['pixel'], strict=True)) <= 4) for p in chosen):
            continue
        chosen.append(item)
    return chosen


def controls(chosen, points, perimeters):
    # Same scan, same image row, away from any mapped burn. No VIIRS
    # detection on the local day or adjacent dates. Never assume no fire.
    index = {d: STRtree(spots) for d,spots in points.items()}
    occupied = {(r['slot'], *r['pixel']) for r in chosen}
    for item in chosen:
        day = datetime.fromisoformat(item['polar']).astimezone(ZONE).date()
        if day.year not in YEARS or day.strftime('%m-%d') in ('01-01','12-31') and day.year in (min(YEARS),max(YEARS)):
            continue
        x, y = item['pixel']
        for dx in (6,-6,9,-9,12,-12):
            if (item['slot'],x+dx,y) in occupied:
                continue
            lat, lon = _coordinates(x+dx, y)
            if not (-38.2 < lat < -27.7 and 140.2 < lon < 154.3):
                continue
            window = Point(lon,lat).buffer(.065)
            if len(perimeters.query(window, predicate='intersects')):
                continue
            if any(len(index[t].query(window,predicate='intersects')) for t in
                   (day+timedelta(days=i) for i in (-1,0,1)) if t in index):
                continue
            require(_pixel(lat,lon) == (x+dx,y), "Control projection changed")
            item['control'] = dict(lat=lat, lon=lon, pixel=[x+dx,y])
            occupied.add((item['slot'], x+dx,y))
            break


def run(root, prior):
    pins = verified_json(root/'sources.json', INPUTS)
    earlier = verified_json(prior/'segments.json', satellite.SOURCES)
    known = {datetime.strptime(key[7:20], "%Y%m%d_%H%M").replace(tzinfo=UTC) for key in earlier}
    rows = list(features(root/'sources',pins))
    groups, skipped, points, tree = candidates(rows, detections(root/'sources',pins), known)
    chosen = first_pass(groups)
    controls(chosen, points, tree)
    counts = dict(perimeters=len(rows), polar_inside_exclusions=dict(skipped), distinct_before=len(groups),
                  roles=dict(Counter(r['role'] for r in chosen)), controls=sum('control' in r for r in chosen))
    publish(root/'plan.json', dict(inputs=INPUTS, earlier=satellite.SOURCES, cases=chosen, counts=counts,
                                   field_evidence=False, acceptance=False))
    print(counts, flush=True)


if __name__ == "__main__":
    os.umask(0o077)
    run(directory(sys.argv[1]),Path(sys.argv[2]))

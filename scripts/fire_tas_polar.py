"""Frozen Tasmanian registry and S-NPP photo-independent overpass selection. No HSD reads."""
from collections import Counter, defaultdict
import csv
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import re
import sys
from zoneinfo import ZoneInfo

from shapely import STRtree, make_valid
from shapely.geometry import MultiPoint, Point, shape

from scripts import fire_nsw_events as nsw, fire_tas_registry as registry
from scripts.fire_nsw_archive import YEARS, directory, require, source
from scripts.fire_occurrence_source import digest, publish, verified_json

ZONE = ZoneInfo("Australia/Hobart")
UTC = timezone.utc
NSW = "独立事件与预警核验-0129/卫星火场"
INDEXES = {
    NSW+"/development/scans.json": "4dc434c8b40149ea7416b1180551be96448da22ebca6daec20264557d9e1762b",
    NSW+"/later/scans.json": "881c15f905a5b908e5bc07ca0b781039fc3776f1ea7618aa4007e974fc22fec5",
    NSW+"/handover/scans.json": "88c78466ec8cccb86dcc6de273da94c759b7ab030298ddd64f951276a57fe5c8",
    "卫星/新火季独立检验-1218/segments.json": nsw.satellite.SOURCES,
    "首烟独立事件与有效值守-0115/维州三起火情/segments.json":
        "f06f32f94206a5ff7cbb32b6e8c70a3efd97fc40a548ad8d566480a643e931e9",
}
OLDER = "7edc3fce5a186b9147c81cb33d5e6423e06f4b49a6402d08cc5e89a5107dba07"
STRICT = "612cbeb33c8d0c2e2dbe416ed43c5c2bf6a33368f302b2af8359936831768213"
WINDOW = timedelta(minutes=15)
SUPPLEMENT = "fa3864f1117e2807a7f69f1e9326df77891d5cc997ba346ad855cd56d5cf0edb"
RANGE = .065
DAY = timedelta(days=1)
STEP = timedelta(minutes=10)
HANDOVER = (datetime(2025,10,12,13,tzinfo=UTC),datetime(2025,11,26,5,tzinfo=UTC))


def used(root):
    """Pin the previous scan manifests, including intended requests that could have failed."""
    times = defaultdict(set)
    def add(name, group):
        require(re.match(r'^HS_H0[89]_\d{8}_\d{4}_B',name), 'Unexpected archive name')
        slot = datetime.strptime(name[7:20], "%Y%m%d_%H%M").replace(tzinfo=UTC)
        times[slot].add(group)
    for path,pin in INDEXES.items():
        for key in verified_json(root/path,pin):
            add(key,path.split('/')[-2])
    raw = (root/'卫星/葵花九号连续复核/SHA256SUMS').read_bytes()
    require(digest(raw)==OLDER, 'Previous sequence changed')
    for line in raw.decode().splitlines():
        if '  HS_H' in line:
            add(line.split('  ')[1],'earlier')
    return times


def boundaries(folder):
    inventory = registry.verify(folder)
    records = inventory['records']
    polygons = {}
    for filename in sorted({row['source'] for row in records}):
        data = json.loads((folder/filename).read_bytes())
        require(digest(data['payload'].encode())==data['response_sha256'], 'Boundary snapshot changed')
        for feature in json.loads(data['payload'])['features']:
            key = feature['properties']['FIRE_ID']
            poly = shape(feature['geometry'])
            require(key not in polygons and poly.geom_type in ('Polygon','MultiPolygon') and not poly.is_empty,
                    'Invalid fire boundary')
            polygons[key] = poly
    require(len(polygons)==len(records), 'Missing fire boundaries')
    return [(r,polygons[r['FIRE_ID']]) for r in records]


def detections(folder):
    pins = verified_json(folder/'sources.json',nsw.INPUTS)
    for year in YEARS:
        name,url = source(year)
        path = nsw.check_source(folder/'sources',pins,name,url)
        with path.open(newline='',encoding='ascii') as file:
            reader = csv.reader(file)
            require(next(reader)==nsw.FIELDS, 'Unknown VIIRS columns')
            for line,row in enumerate(reader,2):
                lat = float(row[0])
                if not -44 < lat < -39 or not 143 < float(row[1]) < 149:
                    continue
                require(len(row)==len(nsw.FIELDS) and row[7:9]==['N','VIIRS'] and row[5][:4]==str(year)
                        and row[9] in ('h','l','n') and row[13] in ('N','D') and math.isfinite(float(row[12])),
                        'Invalid VIIRS row')
                stamp = datetime.fromisoformat(row[5]+'T'+row[6].zfill(4)+'+00:00')
                yield stamp, dict(lat=lat,lon=float(row[1]),year=year,line=line,polar=stamp.isoformat(),
                                  kind=row[14],confidence=row[9],daylight=row[13],frp=float(row[12]))


def dates(row):
    def local(k):
        return datetime.fromtimestamp(row[k]/1000,ZONE).date() if row.get(k) else None
    return local('IGN_DATE'),local('INCD_END')


def guarded(day):
    # The adjacent *local* days must be wholly inside our UTC archive.
    return (datetime.combine(day-DAY,datetime.min.time(),ZONE).astimezone(UTC).year in YEARS
            and datetime.combine(day+2*DAY,datetime.min.time(),ZONE).astimezone(UTC).year in YEARS)


def slot_conflicts(time,times):
    return sorted(set(times.get(time,())) | set(times.get(time-STEP,())))


def version(slot):
    return 'H08' if HANDOVER[0] <= slot < HANDOVER[1] else 'H09'


def match(row,poly,day,loc):
    start,end = dates(row)
    return start and end and start <= day <= end and poly.contains(loc)


def nearby(row,day):
    # Unknown or conflicting dates must not silently remove a competing perimeter.
    if not row.get('candidate'):
        return True
    start,end = dates(row)
    return not (start and end and (start>day+DAY or end<day-DAY))


def events(rows,signals):
    records,originals = zip(*rows,strict=True)
    polygons = [g if g.is_valid else make_valid(g) for g in originals]
    tree = STRtree(polygons)
    seen = Counter(r['INCD_NO'] for r in records)
    points = defaultdict(list)
    groups = defaultdict(list)
    skipped = Counter()
    for stamp,signal in signals:
        day = stamp.astimezone(ZONE).date()
        point = Point(signal['lon'],signal['lat'])
        points[day].append((point,signal['kind'],stamp))
        if signal['kind']!='0' or signal['confidence'] not in ('n','h'):
            continue
        ids = [int(j) for j in tree.query(point) if match(records[j],polygons[j],day,point)]
        if not ids:
            continue
        if len(ids)!=1:
            skipped['ambiguous']+=1
            continue
        i, = ids
        record = records[i]
        if not (record['isolated'] and record['candidate'] and seen[record['INCD_NO']]==1):
            skipped['identity_or_overlap']+=1
            continue
        if not originals[i].is_valid or not guarded(day):
            skipped['shape_or_partial_day']+=1
            continue
        if any(j!=i and nearby(records[j],day)
               for j in tree.query(point,predicate='dwithin',distance=RANGE)):
            skipped['near_another_perimeter']+=1
            continue
        groups[i].append((stamp,signal))
    return groups,points,tree,skipped


def context(points,day,stamp=None):
    return [(p,kind) for d in (day-DAY,day,day+DAY) for p,kind,t in points.get(d,())
            if stamp is None or abs(t-stamp)<=WINDOW]


def conflict(point,polygon,peers):
    # Reject any return beyond the perimeter (including low confidence) and
    # non-vegetation or unclassified sources even inside the perimeter.
    return any(point.distance(p)<=RANGE and (kind!='0' or not polygon.contains(p)) for p,kind in peers)


def control(item,perimeters,peers,hull,occupied):
    x,y = item['pixel']
    for step in (6,-6,9,-9,12,-12):
        key = item['slot'],x+step,y
        lat,lon = nsw._coordinates(x+step,y)
        p = Point(lon,lat)
        if (key in occupied or not hull.contains(p)
                or len(perimeters.query(p,predicate='dwithin',distance=RANGE))
                or any(p.distance(q)<=RANGE for q,_ in peers)):
            continue
        require(nsw._pixel(lat,lon)==(x+step,y) and nsw.segment_number(lat,lon)==item['segment'],
                'Mismatched control projection')
        occupied.add(key)
        return dict(lat=lat,lon=lon,pixel=[x+step,y],land_verified=False)


def reserved(strict):
    previous,ids = defaultdict(set),set()
    for item in strict['cases']:
        ids.add(item['id'])
        at = datetime.fromisoformat(item['slot'])
        previous[at].add('tasmanian_primary')
        previous[at-STEP].add('tasmanian_primary')
    return previous,ids


def choose(rows,signals,times,strict=None):
    occupied_slots,ids = reserved(strict) if strict is not None else ({},set())
    groups,points,tree,skipped = events(rows,signals)
    earlier,excluded = [],[]
    for i,values in groups.items():
        # Earliest eligible minute, then CSV line, before holdout and heat-source checks.
        # Never move on to a later, more convenient minute or a hotter detection.
        stamp,signal = min(values,key=lambda v:(v[0],v[1]['line']))
        row,polygon = rows[i]
        day = stamp.astimezone(ZONE).date()
        slot = nsw.slot_for(stamp)
        lat,lon = signal['lat'],signal['lon']
        pixel,center,radius = nsw._footprint(lat,lon)
        start,end = dates(row)
        key = row['INCD_NO']
        season = int(row['IGN_SEASON'])
        item = dict(signal,id=key,name=row['FIRE_NAME'].strip(),season=season//10000*100+season%100,
                    object_id=row['FIRE_ID'],source_object_id=row['OBJECTID'],start=start.isoformat(),
                    end=end.isoformat(),repaired=False,area_ha=row['FIRE_AR_HA'],role='wildfire',
                    pixel=list(pixel),slot=slot.isoformat(),segment=nsw.segment_number(lat,lon),
                    center_inside=polygon.contains(Point(*reversed(center))),radius_m=radius,
                    satellite=version(slot),prior_scans=slot_conflicts(slot,times))
        reasons = []
        if item['prior_scans']:
            reasons.append('previous_archive')
        if version(slot-STEP)!=item['satellite']:
            reasons.append('handover')
        if key in ids:
            reasons.append('primary_incident')
        if slot_conflicts(slot,occupied_slots):
            reasons.append('primary_slot')
        # The disjoint secondary contrast only checks the same polar overpass.
        # Controls still use the entire three-day screen.
        if conflict(Point(lon,lat),polygon,context(points,day,stamp if strict is not None else None)):
            reasons.append('other_heat')
        if reasons:
            excluded.append(dict(item,reasons=reasons))
        else:
            earlier.append(item)
    chosen = nsw.first_pass({r['id']:[r] for r in earlier})
    for item in earlier:
        if item not in chosen:
            excluded.append(dict(item,reasons=['near_duplicate']))
    occupied = {(r['slot'],*r['pixel']) for r in chosen}
    hull = MultiPoint([p.representative_point() for _,p in rows]).convex_hull
    for item in chosen:
        day = datetime.fromisoformat(item['polar']).astimezone(ZONE).date()
        ref = control(item,tree,context(points,day),hull,occupied)
        if ref:
            item['control'] = ref
    require(len({r['id'] for r in chosen})==len(chosen)==len({r['object_id'] for r in chosen}),
            'Duplicate incident')
    counts = dict(perimeters=len(rows),polar_points=sum(map(len,points.values())),polar_exclusions=dict(skipped),
                  distinct_before=len(groups),excluded=dict(Counter(k for r in excluded for k in r['reasons'])),
                  wildfire=len(chosen),controls=sum('control' in r for r in chosen),
                  slots=len({r['slot'] for r in chosen}),prior_slots=len(times),
                  centers_inside=sum(r['center_inside'] for r in chosen))
    return dict(cases=chosen,excluded=excluded,counts=counts)


def build(root,folder,primary=None):
    strict = verified_json(primary/'plan.json',STRICT) if primary is not None else None
    plan = choose(boundaries(folder),detections(root/NSW),used(root),strict)
    if strict is not None:
        dropped = {item['id']:item for item in strict['excluded'] if 'other_heat' in item['reasons']}
        require(all(r['id'] in dropped and all(dropped[r['id']][k]==r[k]
                    for k in ('slot','year','line','polar','pixel','object_id')) for r in plan['cases']),
                'Supplement changed the selected polar return')
        plan.update(primary=STRICT,alternative_heat_window_minutes=15,three_day_conflicts=True)
    plan.update(inputs=nsw.INPUTS,registry=registry.PIN,previous=INDEXES,older=OLDER,
                offset_minutes=[-10,0],margin_degrees=RANGE,zone=ZONE.key,training=False,acceptance=False,
                field_evidence=False,control_truth=False,date_resolution='day',weather_verified=False)
    expected = STRICT if strict is None else SUPPLEMENT
    require(digest(registry.encode(plan))==expected, 'Frozen polar panel changed')
    return plan


def run(root,folder,output,primary=None):
    plan = build(root,folder,primary)
    publish(directory(output)/'plan.json',plan)
    print(digest((output/'plan.json').read_bytes()),plan['counts'])


if __name__=='__main__':
    os.umask(0o077)
    run(*map(Path,sys.argv[1:]))

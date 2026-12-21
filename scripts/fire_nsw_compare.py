"""Pre-specified H09 point replay. The predictor never sees the source label or future scans."""
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timedelta
import json
from math import isfinite
import os
from pathlib import Path
import sys

from generic_agents import fire_thermal, fire_hsd
from scripts import fire_h09_point_score as service
from scripts import fire_nsw_events as cohort
from scripts import fire_nsw_scans as archive
from scripts.fire_nsw_archive import require
from scripts.fire_occurrence_source import digest, publish, verified_json

RULES = ('primary', 'contrast', 'repeat', 'rising')
TAGS = ('wildfire', 'prescribed', 'control')


def eligible(report):
    return (report.get('quality') in ('usable', 'suspect') and report.get('daylight') in ('night','day')
            and all(type(report.get(k)) in (float, int) and isfinite(report[k]) for k in
                    ('bt07_k','bt13_k','delta_k','excess07_k','excess_delta_k'))
            and bool(report.get('background_count')))


def screen(current, previous):
    # Each addition is a workbench review candidate, never a field alarm.
    if not eligible(current):
        return dict.fromkeys(RULES, None)
    if current['anomaly'] is True:
        return dict.fromkeys(RULES, True)
    day = current['daylight'] == 'day'
    sw, diff = current['excess07_k'], current['excess_delta_k']
    single = sw >= (6 if day else 4) and diff >= (5 if day else 3)
    paired = rising = False
    if eligible(previous) and previous['pixel'] == current['pixel'] and previous['daylight'] == current['daylight']:
        gap = (datetime.fromisoformat(current['observed_at']) - datetime.fromisoformat(previous['observed_at']))
        if 540 <= gap.total_seconds() <= 660 and min(sw,diff) >= (4 if day else 2.5):
            old_sw, old_diff = previous['excess07_k'], previous['excess_delta_k']
            paired = min(old_sw,old_diff) >= (4 if day else 2.5)
            rising = min(sw-old_sw, diff-old_diff) >= (4 if day else 2.5)
    return dict(primary=False, contrast=single, repeat=paired, rising=paired or rising)


def rules():
    # Freeze the detector and acquisition contract before a result is opened.
    modules = (Path(__file__), Path(service.__file__), Path(fire_thermal.__file__),
               Path(fire_hsd.__file__), Path(archive.__file__), Path(cohort.__file__))
    return dict(plan=archive.PLAN, files={p.name:digest(p.read_bytes()) for p in modules},
                offsets=archive.OFFSETS, methods=RULES, acceptance=False, field_evidence=False)


def freeze(root):
    publish(root/'rules.json', rules())
    return digest((root/'rules.json').read_bytes())


def samples(root, part):
    """Unique keys use the same native-grid centre for reference and control panels."""
    keys = {}
    for item in archive.samples(root,part):
        for location in ([item, item['control']] if 'control' in item else [item]):
            x,y = location['pixel']
            point = fire_hsd._coordinates(x,y)
            require(fire_hsd._pixel(*point) == (x,y) == fire_hsd._pixel(location['lat'],location['lon']),
                    "Point falls in another pixel")
            require(fire_hsd.segment_number(*point) == item['segment'], "Segment mismatch")
            identity = digest(f'{item["slot"]}/{x}/{y}'.encode())
            require(identity not in keys, "Repeated cell in same pass")
            keys[identity] = (item['slot'], point)
    return keys


def evaluate(job):
    directory, identity, (stamp, point) = job
    slot = datetime.fromisoformat(stamp)
    previous, current = [service.score(directory,slot+timedelta(minutes=t),*point) for t in archive.OFFSETS]
    return dict(key=identity, previous=previous, current=current, decisions=screen(current, previous))


def predict(root, part, recipe, files):
    path = root/part
    require(freeze(root) == recipe, "Unfrozen rules")
    archive.checked_files(root,part,files)
    keys = samples(root, part)
    binding = digest((recipe+files).encode())
    cache = archive.directory(path/('points-'+binding[:16]))
    jobs = [(path, key, keys[key]) for key in sorted(keys) if not (cache/key).exists()]
    with ProcessPoolExecutor(4) as pool:
        for n, record in enumerate(pool.map(evaluate, jobs),1):
            publish(cache/record['key'],record)
            if n%50 == 0:
                print("scored",n,len(jobs),flush=True)
    records = {}
    for key in sorted(keys):
        row = json.loads((cache/key).read_bytes())
        require(row['key'] == key and row['decisions'] == screen(row['current'],row['previous']), "Corrupt result")
        for data in (row['current'],row['previous']):
            if data['pixel']:
                require(data['pixel'] == list(fire_hsd._pixel(*keys[key][1])), "Moved pixel")
        records[key] = row
    publish(path/'predictions.json',dict(recipe=recipe,files=files,part=part,records=records))
    return digest((path/'predictions.json').read_bytes())


def aligned(stamp, current):
    # FIRMS reports minutes. Both bands must be within 6 minutes of
    # every second in the original minute, without rounding times.
    start = datetime.fromisoformat(stamp)
    return all(current.get(k) and -300 <= (datetime.fromisoformat(current[k])-start).total_seconds() <= 360
               for k in ('observed_at','observed13_at'))


def count(records):
    good = [r for r in records if r['eligible']]
    return dict(planned=len(records),quality=dict(Counter(r['quality'] for r in records)), eligible=len(good),
                paired=sum(r['paired'] for r in good), hits={k:sum(r[k] is True for r in good) for k in RULES},
                missed={k:sum(r[k] is False for r in good) for k in RULES})


def line_clock(report, stamp):
    if not report.get("observed_at") or not report.get("observed13_at"):
        return None
    start = datetime.fromisoformat(stamp)
    return [(datetime.fromisoformat(report[k])-start).total_seconds() for k in ("observed_at", "observed13_at")]


def preceding(previous, current, stamp):
    # Use the newest pair actually observed by the start of the polar minute.
    # A known later bad reading cannot be replaced with a prior hot reading.
    for level, frame in (("current", current), ("previous", previous)):
        delay = line_clock(frame, stamp)
        if delay and -660 <= min(delay) and max(delay) <= 0:
            return dict(which=level, delay=delay, eligible=eligible(frame), primary=frame.get("anomaly"))
    return dict(which=None, delay=None, eligible=False, primary=None)


def geometry(root):
    pins = verified_json(root/'sources.json', cohort.INPUTS)
    return {m['OBJECTID']:poly for m,poly,_ in cohort.features(root/'sources',pins)}


def conservative_interior(item, perimeter):
    # A circumscribed box is deliberately stricter than covering the centre.
    from math import cos, radians
    from shapely.geometry import box
    lat, lon = fire_hsd._coordinates(*item["pixel"])
    dy = item['radius_m']/109000
    dx = dy/cos(radians(abs(lat)+dy))
    return perimeter.covers(box(lon-dx,lat-dy,lon+dx,lat+dy))


def compare(root, part, recipe, files, prediction):
    require(freeze(root) == recipe, "Rule hash mismatch")
    data = verified_json(root/part/'predictions.json', prediction)
    require((data['part'],data['recipe'],data['files']) == (part,recipe,files), "Prediction lineage mismatch")
    records = dict(data['records'])
    outcomes = []
    shapes = geometry(root)
    for target in archive.samples(root,part):
        for tag in ([target['role'],'control'] if 'control' in target else [target['role']]):
            loc = target['control'] if tag == 'control' else target
            x,y = loc['pixel']
            key = digest(f'{target["slot"]}/{x}/{y}'.encode())
            row = records.pop(key)
            current, prior = row['current'], row['previous']
            status = current['quality']
            valid_time = aligned(target['polar'], current)
            ok = eligible(current) and valid_time
            if current['observed_at'] and not valid_time:
                status = 'time_mismatch'
            gap = (datetime.fromisoformat(current['observed_at']) - datetime.fromisoformat(prior['observed_at'])
                   if ok and eligible(prior) else None)
            paired = (gap is not None and 540 <= gap.total_seconds() <= 660
                      and prior['daylight'] == current['daylight'] and prior['pixel'] == current['pixel'])
            answers = row['decisions'] if ok else dict.fromkeys(RULES,None)
            outcomes.append(dict(key=key, event=target['id'], tag=tag, season=target['season'],
                                 origin=target['role'],
                                 polar=target['polar'], slot=target['slot'], observed_at=current['observed_at'],
                                 quality=status, light=current['daylight'], eligible=ok, paired=paired,
                                 delay=line_clock(current,target['polar']),
                                 as_of=preceding(prior,current,target['polar']),
                                 interior=tag!='control' and conservative_interior(target,shapes[target['object_id']]),
                                 center_inside=target['center_inside'] if tag!='control' else None,
                                 repaired=target['repaired'] if tag!='control' else None, **answers))
    require(not records, "Unmatched predictions")
    groups = {}
    for tag in TAGS:
        rows = [r for r in outcomes if r['tag']==tag]
        groups[tag] = dict(all=count(rows),day=count([r for r in rows if r['light']=='day']),
                           night=count([r for r in rows if r['light']=='night']))
        groups[tag]['usable_only'] = count([r for r in rows if r['quality']=='usable'])
        groups[tag]['paired_only'] = count([r for r in rows if r['paired']])
        asof = [r['as_of'] for r in rows if r['as_of']['eligible']]
        groups[tag]['as_of_polar_minute'] = dict(eligible=len(asof), hits=sum(r['primary'] is True for r in asof))
        groups[tag]['later_than_polar_minute'] = sum(bool(r['delay']) and max(r['delay'])>=60 for r in rows)
        if tag != 'control':
            groups[tag]['interior_unrepaired'] = count([r for r in rows if r['interior'] and not r['repaired']])
            groups[tag]['inside_unrepaired'] = count([r for r in rows if r['center_inside'] and not r['repaired']])
    matched = Counter(r['event'] for r in outcomes if r['origin']=='wildfire' and r['eligible'])
    groups['same_scan'] = {tag:count([r for r in outcomes if r['tag']==tag and matched[r['event']]==2])
                           for tag in ('wildfire','control')}
    result = dict(prediction=prediction,summary=groups,outcomes=outcomes,acceptance=False,field_evidence=False)
    publish(root/part/'comparison.json',result)
    return digest((root/part/'comparison.json').read_bytes())


if __name__ == '__main__':
    os.umask(0o077)
    folder = archive.directory(sys.argv[1])
    if len(sys.argv) == 2:
        print(freeze(folder))
    else:
        group, code, scans = sys.argv[2:5]
        if len(sys.argv) == 5:
            print(predict(folder,group,code,scans))
        else:
            print(compare(folder,group,code,scans,sys.argv[5]))

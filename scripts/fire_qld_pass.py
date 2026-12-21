"""Post-hoc 2023 S-NPP pass localisation. Never use reference points for live alerts."""
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
import csv
from datetime import datetime, timedelta
import json
import math
from multiprocessing import get_context
import os
from pathlib import Path
from statistics import median
import sys

from shapely.geometry import Point, shape

from generic_agents import fire_hsd as hsd
from scripts import fire_qld_polar as polar, fire_qld_trial as trial
from scripts.fire_nsw_archive import directory, require, source
from scripts.fire_occurrence_source import digest, publish, verified_json

SOURCE = '昆士兰火场与葵花观测-0215'
DEST = '林区火点定位与过境复核-0216/过境定位'
PANELS = '795e32e88661f428626eb1cca275b7c74881b5bda309e0d71ddca9908eca405f'
CLOUD = 'e2a302ccb869a4d8f6b379e8de9f646e4bc3d838e0bd89311a05388f1040b91a'
PINS = {
    'results.json': '87b07190377f4147dcc927a6bd1334d5f214e7779c8e0387ddf37fe95ac61e1d',
    'predictions.json': '69313fdf29cf110b5046cbbbad60b4f95809fa337d4e1d91abe2c3801d5079ab',
    'development/scans.json': '95be7582c8b5e179bb060fe57acf2a671e38a82d411c87668eda1506db57f5cf',
}


def development(stamp):
    t = datetime.fromisoformat(stamp)
    require(t.year == 2023 and t.utcoffset() == timedelta(0) and not t.second and not t.microsecond,
            'Expected a development minute in UTC')
    return t


def boundaries(folder, wanted):
    # Lookup only the original registrations identified by the frozen development results.
    pins = verified_json(folder/'catalog.json', polar.CATALOG)['index']
    ids = sorted(verified_json(folder/'rows.json', pins['rows.json'])['response']['objectIds'])
    pages = {ids.index(i) // polar.catalog.PAGE * polar.catalog.PAGE for i in wanted}
    result = {}
    for start in sorted(pages):
        name = 'page-%05d.json' % start
        for feature in verified_json(folder/name, pins[name])['response']['features']:
            p = feature['properties']
            if p['objectid'] in wanted:
                result[p['objectid']] = p, shape(feature['geometry'])
    require(result.keys() == wanted, 'Incomplete perimeter set')
    return result


def points(reader, minutes):
    require(next(reader) == polar.tas.nsw.FIELDS, 'Changed schema')
    found = defaultdict(list)
    times = {(t.date().isoformat(), t.strftime('%H%M')): t for t in minutes}
    for line, row in enumerate(reader, 2):
        t = times.get((row[5], row[6].zfill(4)))
        if t is None or row[7:9] != ['N', 'VIIRS'] or row[14] != '0' or row[9] not in ('n', 'h'):
            continue
        lon, lat, frp = float(row[1]), float(row[0]), float(row[12])
        if not (-30 < lat < -9 and 137 < lon < 155):
            continue
        require(math.isfinite(frp) and frp >= 0, 'Invalid FRP')
        found[t].append(dict(line=line, lon=lon, lat=lat, confidence=row[9], phase=row[13], frp_mw=frp))
    return found


def locate(key, item, boundary, candidates):
    t, slot = development(item['polar']), development(item['slot'])
    prop, geom = boundary
    start, end = polar.window(prop)
    require(start <= t and t+timedelta(minutes=1) <= end and item['group'].split('_')[0] == prop['type'],
            'Registration mismatch')
    cells = defaultdict(list)
    for row in candidates:
        if geom.contains(Point(row['lon'], row['lat'])):
            pixel = hsd._pixel(row['lat'], row['lon'])
            cells[pixel].append(row)
    require(cells, 'Original point missing')
    first = next(iter(cells))
    require(digest(f'{slot.isoformat()}/{first[0]}/{first[1]}'.encode()) == key
            and polar.slot_for(t, first[1]) == slot, 'First location changed')
    return cells


def in_window(a, b):
    return max(abs(a[0]-b[0]), abs(a[1]-b[1])) <= 10 and (a[1]-1)//550 == (b[1]-1)//550


def check_files(folder, scans, slot, first):
    part = (first[1]-1)//550 + 1
    for when in (slot-polar.STEP, slot):
        for band in (7, 13):
            name, _ = trial.panels.band_file(when, band, part)
            path = folder/name
            pin = scans[name]
            require(not path.is_symlink() and (digest(path.read_bytes()) == pin if pin else not path.exists()),
                    'Scan availability or content changed')


def observation(t, current):
    timing = trial.study.aligned(t, current)
    primary = current['anomaly'] if timing and trial.study.eligible(current) else None
    return dict(primary=primary, delay_s=trial.study.line_clock(current, t),
                quality='time_mismatch' if current.get('observed_at') and not timing else current['quality'],
                **{k: current.get(k) for k in ('observed_at', 'observed13_at', 'excess07_k', 'excess_delta_k')})


def diagnose(job):
    folder, key, item, cells, prediction, scans = job
    slot = development(item['slot'])
    first = next(iter(cells))
    check_files(folder, scans, slot, first)
    row = trial.score((folder, key, (slot, hsd._coordinates(*first))))
    meta = {k: item[k] for k in ('group', 'slot', 'polar', 'center_inside', 'same_area', 'object_id')}
    require(row == prediction and trial.compare(meta, row) == item, 'Frozen prediction not reproduced')
    reports = []
    for pixel, hotspots in cells.items():
        score = None
        if in_window(first, pixel):
            # Restrict target centres to the archived window. Use the standard
            # neighbourhood around each centre, never search it for a hotter target.
            current = row['current'] if pixel == first else trial.study.service.score(
                folder, slot, *hsd._coordinates(*pixel))
            require(current['pixel'] in (None, list(pixel)), 'Pixel mismatch')
            score = observation(item['polar'], current)
        reports.append(dict(pixel=list(pixel), points=hotspots,
                            sum_frp_mw=round(sum(p['frp_mw'] for p in hotspots), 4), score=score))
    require(reports[0]['score']['primary'] is item['primary'], 'Changed primary decision')
    return dict(original=item, cells=reports)


def summary(rows):
    stats = dict(events=len(rows), original_unknown=0, original_positive=0, original_negative=0,
                 hotspots=0, pixels=0, extra_pixels_in_window=0, extra_unknown=0, extra_positive=0,
                 multiple_pixels=0, stronger_point=0, stronger_other_pixel=0, missed_with_other_hit=0,
                 unknown_with_other_hit=0)
    for row in rows:
        first, *rest = row['cells']
        extra = [c for c in rest if c['score'] is not None]
        primary = row['original']['primary']
        points_in_event = [p for c in row['cells'] for p in c['points']]
        stats['hotspots'] += len(points_in_event)
        stats['pixels'] += len(row['cells'])
        stats['multiple_pixels'] += bool(rest)
        stats['stronger_point'] += any(p['frp_mw'] > points_in_event[0]['frp_mw'] for p in points_in_event)
        stats['stronger_other_pixel'] += any(c['sum_frp_mw'] > first['sum_frp_mw'] for c in rest)
        stats['extra_pixels_in_window'] += len(extra)
        stats['extra_unknown'] += sum(c['score']['primary'] is None for c in extra)
        hits = sum(c['score']['primary'] is True for c in extra)
        stats['extra_positive'] += hits
        stats['original_unknown'] += primary is None
        stats['original_positive'] += primary is True
        stats['original_negative'] += primary is False
        stats['missed_with_other_hit'] += primary is False and bool(hits)
        stats['unknown_with_other_hit'] += primary is None and bool(hits)
    return stats


def frp_ranges(records):
    """Within-event differences in MW. Cell totals describe VIIRS points only."""
    first_points, point_gains, cell_gains = [], [], []
    for row in records:
        cells = row['cells']
        first = cells[0]['points'][0]['frp_mw']
        first_points.append(first)
        point_gains.append(max(p['frp_mw'] for c in cells for p in c['points']) - first)
        cell_gains.append(max(c['sum_frp_mw'] for c in cells) - cells[0]['sum_frp_mw'])
    return dict(first_median_mw=median(first_points), max_point_gain_mw=round(max(point_gains), 4),
                max_cell_gain_mw=round(max(cell_gains), 4))


def clock_relation(delay):
    """A minute timestamp does not establish ordering within that minute."""
    if delay is None:
        return 'unavailable'
    require(len(delay) == 2 and all(math.isfinite(x) for x in delay), 'Bad line clocks')
    if min(delay) >= 60:
        return 'after'
    if max(delay) < 0:
        return 'before'
    return 'unresolved'


def cloud_review(row, panels, masks):
    # Neither a delayed cloud product nor a reference point outside the
    # original cell can change the predictions for the original case.
    original, first = row['original'], row['cells'][0]
    item, reference = panels[original['object_id']], first['points'][0]
    require(item['year'] == 2023 and item['pixel'] == first['pixel']
            and all(item[k] == original[k] for k in ('slot', 'polar'))
            and all(item[k] == reference[k] for k in ('line', 'lat', 'lon', 'confidence', 'phase')),
            'Reference line changed')
    mask = masks[original['key']]
    if mask['mask'] not in ('missing_product', 'missing_band'):
        require(mask['slot'] == original['slot'] and mask['satellite'] == 9, 'Different cloud scan')
    return dict(key=original['key'], mask=mask['mask'], lag_s=mask.get('lag_s'),
                timing=clock_relation(first['score']['delay_s']), light=original['light'],
                quality=first['score']['quality'], primary=original['primary'])


def run(root):
    src = root/SOURCE
    results, predictions, scans = [verified_json(src/name, pin) for name, pin in PINS.items()]
    rows = {k: r for k, r in results['records'].items() if r['group'] != 'control'}
    minutes = {development(r['polar']) for r in rows.values()}
    require(all(development(r['slot']) for r in rows.values()) and scans['stage'] == 'development',
            'Not a development case')
    areas = boundaries(src/'州火场登记', {r['object_id'] for r in rows.values()})
    archive, nsw = root/polar.tas.NSW, polar.tas.nsw
    pins = verified_json(archive/'sources.json', nsw.INPUTS)
    path = nsw.check_source(archive/'sources', pins, *source(2023))
    with path.open(newline='', encoding='ascii') as stream:
        fixes = points(csv.reader(stream), minutes)
    jobs = []
    for key, item in rows.items():
        cells = locate(key, item, areas[item['object_id']], fixes[development(item['polar'])])
        jobs.append((src/'development', key, item, cells, predictions['records'][key], scans['files']))
    with ProcessPoolExecutor(4, mp_context=get_context('spawn')) as pool:
        records = list(pool.map(diagnose, jobs))
    stats = {g: summary([r for r in records if r['original']['group'] == g])
             for g in sorted({r['group'] for r in rows.values()})}
    out = directory(root/DEST)
    publish(out/'pass.json', dict(records=records, summary=stats, post_hoc=True,
            sources=dict(PINS, catalog=polar.CATALOG, viirs=pins[path.name]), **polar.OFFLINE))
    panel = verified_json(src/'panels.json', PANELS)['partitions']['development']['items']
    anchors = {v['object_id']: v for v in panel}
    require(len(anchors) == len(panel) == len(rows), 'Duplicate or missing event')
    clouds = verified_json(src/'cloud/postcheck.json', CLOUD)
    require(clouds['source'] == PINS['results.json'], 'Unexpected cloud comparison')
    groups = {}
    for g in stats:
        events = [r for r in records if r['original']['group'] == g]
        review = [cloud_review(r, anchors, clouds['items']) for r in events]
        misses = [r for r in review if r['primary'] is False]
        groups[g] = dict(**frp_ranges(events), misses_by_mask=Counter(r['mask'] for r in misses),
                         misses_by_clock=Counter(r['timing'] for r in misses), checks=review)
    publish(out/'visibility.json', dict(groups=groups, source=digest((out/'pass.json').read_bytes()),
            cloud=CLOUD, panels=PANELS, post_hoc=True, **polar.OFFLINE))
    print(json.dumps({g: groups[g]['misses_by_mask'] for g in groups}, sort_keys=True))


if __name__ == '__main__':
    os.umask(0o077)
    run(Path(sys.argv[1]).resolve())

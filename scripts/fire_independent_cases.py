"""Frozen public MTBS/WFIGS history, not a camera test or proof of no-fire background."""
import argparse
from collections import Counter, defaultdict
from datetime import datetime
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path

from scripts import fire_occurrence as occurrence, fire_perimeter as perimeter
from scripts.fire_blind_infer import check, freeze
from scripts.fire_blind_server import private_folder
from scripts.fire_rtdetr_private import verified

OBSERVATIONS = '09c812b8977690f31bb63bbef1bd6e70e6b5b21897bece113450757de3563959'
OUTPUT = '独立野火与烟羽时空核验-0406'
CUT = '2025-01-01'
PINS = dict(observations=OBSERVATIONS, sources=occurrence.SNAPSHOT, labels=perimeter.LABELS_SHA,
            inputs=perimeter.INPUTS_SHA, summary=perimeter.SUMMARY_SHA, incidents=perimeter.INDEX,
            boundaries=perimeter.GEOMETRY, plan=perimeter.PLAN)


def exclusions(parent, offsets):
    check(len(offsets) == 2 and all(type(x) is bool for x in offsets), 'Missing BOA provenance')
    check(parent is None or isinstance(parent, str) and parent.strip(), 'Invalid parent')
    return (['complex_member'] if parent else []) + ([] if all(offsets) else ['boa_metadata'])


def period(before, discovery, after):
    dates = [datetime.fromisoformat(t) for t in (before, after)]
    check(all(t.tzinfo and t.utcoffset().total_seconds() == 0 for t in dates)
          and dates[0].timestamp() < discovery < dates[1].timestamp(), 'Invalid discovery interval')
    # A descriptive split only. Pairs straddling the date are never put on either side.
    return 'earlier' if after[:10] < CUT else 'later' if before[:10] >= CUT else 'crosses_cut'


def array(root, item, folder, shape, dtype):
    import numpy as np
    check(item['file'] == folder+'/'+item['key']+'.npy' and item['shape'] == list(shape))
    blob = verified(root/item['file'], item['sha256'])
    data = np.load(BytesIO(blob), allow_pickle=False)
    check(data.shape == shape and data.dtype == dtype, 'Unexpected grid')
    return data


def product(root, record, descriptor, expected):
    check(descriptor['key'] == expected)
    meta = json.loads(verified(root/'pieces'/(expected+'.json'), descriptor['stac_sha256']))
    properties = meta['properties']
    uri = properties['s2:product_uri']
    base = perimeter.scene(expected)
    check(meta['id'] == base.split('/')[-1] and descriptor['url'] == base+'/'+meta['id']+'.json'
          and descriptor['product'] == uri and uri.startswith('S2'+expected[0]+'_MSIL2A_'+expected[6:14])
          and '_T'+expected[1:6]+'_' in uri and properties['platform'] == 'sentinel-2'+expected[0].lower()
          and properties['datetime'] == descriptor['utc'] and descriptor['utc'][:10].replace('-', '') == expected[6:14]
          and properties['proj:epsg'] == record['epsg'] == 32600+int(expected[1:3]), 'Changed product')
    x, y = record['origin']
    for band, name in perimeter.BANDS.items():
        asset = meta['assets'][name]
        check(asset['href'] == base+'/'+band+'.tif' and asset['proj:transform'] == [20, 0, x, 0, -20, y])
        if band != 'SCL':
            calibration = asset['raster:bands'][0]
            check(calibration.get('offset') == -.1 and calibration.get('scale') == .0001)
    return properties.get('earthsearch:boa_offset_applied')


def exterior(data, mask):
    import numpy as np
    outside = mask == 0  # excludes the 240 m buffer, not an independently labelled negative
    scl = data[..., 2]
    return {name: int((outside & np.isin(scl, codes).any(axis=0)).sum()) for name, codes in
            [('cloud_or_shadow', (3, 8, 9, 10)), ('snow', (11,)), ('water', (6,)), ('no_data', (0,))]}


def spatial(root, record, feature, label, image, seen):
    import numpy as np
    check(tuple(image['bounds']) == perimeter.corners(record) and image['epsg'] == record['epsg'])
    west, south, east, north = image['bounds']
    lon, lat = perimeter.transformer(record['epsg']).transform((west+east)/2, (south+north)/2,
                                                               direction='INVERSE')
    check(max(abs(x-y) for x, y in zip((lon, lat), record['center'], strict=True)) < 1e-7)
    crossing = perimeter.crossing(root, record, cached=True)
    check(crossing == label['intersections'] and len(crossing) == 1
          and all(record[k] == crossing[0][k] for k in ('map_id', 'fire_id', 'irwinid', 'ig_date', 'fire_type')),
          'Competing perimeter')
    mask = array(root, label, 'perimeters', (512, 512), np.uint8)
    check(np.array_equal(mask, perimeter.mask_window(record, feature)), 'Incorrect boundary grid')
    data = array(root, image, 'data', (2, 512, 512, 3), np.uint16)
    for frame in data:
        pin = sha256(frame.tobytes()).hexdigest()
        check(pin not in seen, 'Repeated pixels')
        seen.add(pin)
    quality = perimeter.quality(mask, *data)
    check(quality['coverage_ok'] and all(label[k] == v for k, v in quality.items()), 'Coverage mismatch')
    return dict(**quality, exterior_scl=exterior(data, mask))


def match(case, event):
    check(all(event[k] == v for k, v in case.items()), 'Detached event or timing')
    check(event['key'] == sha256((case['fire_id']+':'+case['irwin']).encode()).hexdigest(),
          'Detached fire identifier')
    for point in (case['initial'], case['mapped']):
        check(point is None or (-90 <= point['lat'] <= 90 and -180 <= point['lon'] <= 180))
    check(case['mapped'] is not None)
    points = event['points']
    check(event['sources'] == sorted({p['satellite'] for p in points})
          and event['minutes'] == len({(p['satellite'], p['t']) for p in points})
          and all(p['kind'] == '0' and p['quality'] and case['start'] <= p['t'] <= case['end'] - 60
                  for p in points), 'Unbound heat observations')


def summarize(events, excluded):
    archive = events + excluded
    for field in ('key', 'irwin', 'map_id', 'fire_id', 'identifier', 'ig_date', 'tile'):
        check(len(set(r[field] for r in archive)) == len(archive), 'Repeated '+field)
    controls = ('cloud_or_shadow', 'snow', 'water', 'no_data')
    return dict(total=len(archive), retained=len(events), excluded=len(excluded),
                exclusions=dict(Counter(k for r in excluded for k in r['reasons'])),
                both_exclusions=sum(len(r['reasons']) == 2 for r in excluded),
                distinct_irwin=len({r['irwin'] for r in events}),
                discovery_years=dict(Counter(str(r['ig_date'])[:4] for r in events)),
                split_utc=CUT, scene_pair_periods=dict(Counter(r['period'] for r in events)),
                first_scene=min(r['pre_utc'] for r in events), last_scene=max(r['post_utc'] for r in events),
                missing_initial=sum(r['initial'] is None for r in events),
                missing_reported_end=sum(r['reported_end'] is None for r in events),
                with_heat=sum(bool(r['sources']) for r in events),
                without_qualifying_heat=sum(not r['sources'] for r in events),
                viirs=sum('N' in r['sources'] for r in events),
                modis=sum(bool(set(r['sources'])-{'N'}) for r in events),
                both_sensors=sum('N' in r['sources'] and len(r['sources']) > 1 for r in events),
                fixed_heat_cases=sum(r['fixed'] > 0 for r in events),
                clear_inside_pixels=sum(r['clear_target'] for r in events),
                clear_exterior_pixels=sum(r['clear_far_background'] for r in events),
                exterior_scl_cases={k: sum(r['exterior_scl'][k] > 0 for r in events) for k in controls})


def load(root):
    import shapely
    root = Path(root).resolve()
    folder = root/'火场边界'
    history = root/'独立火情核实-1218'
    source = history/'source'
    obs = json.loads(verified(history/'observations.json', OBSERVATIONS))
    check(obs['sources'] == occurrence.SNAPSHOT and obs['perimeters'] == perimeter.LABELS_SHA
          and obs['summary'] == occurrence.summary(obs['events']))
    files = occurrence.verify(root, source)
    cases, polygons = occurrence.cohort(folder, source)
    # Rebuild each pixel/incident association from the six original FIRMS
    # archives. A digest of the processed table alone cannot verify the join.
    tree = shapely.STRtree(polygons)
    interior = defaultdict(list)
    for path in files:
        for i, point in occurrence.hotpoints(path, tree):
            interior[i].append(point)
    rebuilt = [occurrence.classify(c, interior[i]) for i, c in enumerate(cases)]
    check(len(files) == 6 and json.loads(json.dumps(rebuilt, allow_nan=False)) == obs['events'],
          'FIRMS replay changed')
    images = json.loads(verified(folder/'inputs.json', perimeter.INPUTS_SHA))
    labels = json.loads(verified(folder/'labels.json', perimeter.LABELS_SHA))
    totals = json.loads(verified(folder/'summary.json', perimeter.SUMMARY_SHA))
    check(totals['usable'] == len(cases) == 116 and totals['decoded'] == len(labels) == len(images) == 129)
    images = {r['key']: r for r in images}
    check(len(images) == len(labels) and images.keys() == {r['key'] for r in labels})
    inventory, eligible = perimeter.inventory(folder, cached=True)
    ids = Counter(r['irwinid'].upper() for r in inventory)
    features = perimeter.polygons(folder, eligible, cached=True)
    records = {r['map_id']: r for r in eligible}
    plan = {r['map_id']: r for r in json.loads(verified(folder/'plan.json', perimeter.PLAN))}
    check(len(plan) == totals['planned'])
    events, excluded, seen, previous = [], [], set(), []
    for case, polygon, event, label in zip(cases, polygons, obs['events'],
                                           (r for r in labels if r['usable']), strict=True):
        match(case, event)
        record = label['record']
        key = case['key']
        check(key == label['key'] and plan[case['map_id']] == record and ids[case['irwin']] == 1
              and all(record[k] == v for k, v in records[case['map_id']].items())
              and perimeter.separated(record, previous), 'Unverified or repeated occurrence')
        previous.append(record)
        bounds = list(polygon.bounds)
        check(-180 <= bounds[0] < bounds[2] <= 180 and -90 <= bounds[1] < bounds[3] <= 90)
        if event['points']:
            check(shapely.contains_xy(polygon, [p['lon'] for p in event['points']],
                                       [p['lat'] for p in event['points']]).all(), 'Heat outside boundary')
        image = images[key]
        flags = [product(folder, record, f, record[k]) for f, k in
                 zip(image['frames'], ('pre_id', 'post_id'), strict=True)]
        reasons = exclusions(case['parent'], flags)
        before, after = (f['utc'] for f in image['frames'])
        evidence = spatial(folder, record, features[case['map_id']], label, image, seen)
        row = dict(**case, **evidence, reasons=reasons, bounds_wgs84=bounds, boa=flags,
                   ig_date=record['ig_date'], tile=record['pre_id'][1:6], pre_utc=before, post_utc=after,
                   period=period(before, case['start'], after), frames=image['frames'],
                   image='火场边界/'+image['file'], image_sha256=image['sha256'],
                   label='火场边界/'+label['file'], label_sha256=label['sha256'],
                   boundary_sha256=label['source_sha256'], sources=event['sources'], minutes=event['minutes'],
                   fixed=event['fixed'], low=event['low'], other=event['other'])
        (excluded if reasons else events).append(row)
    summary = summarize(events, excluded)
    return dict(protocol='mtbs_occurrence_v1', pins=PINS, summary=summary, events=events, excluded=excluded,
                retrospective=True, visible_smoke=None, no_fire_controls=False, acceptance=False,
                training=False, field_evidence=False)


def run(root):
    out = root/OUTPUT
    check(out.absolute() == out.resolve())
    private_folder(out)
    report = load(root)
    return freeze(out/'independent.json', report)


if __name__ == '__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    print(run(parser.parse_args().root))

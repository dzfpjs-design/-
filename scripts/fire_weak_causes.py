"""Stratify the complete polar-defined single-cell denominator, without refitting."""
import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
from hashlib import sha256
import json
from math import cos, radians
from pathlib import Path
from statistics import median

from generic_agents.fire_thermal import distance_m
from scripts import fire_weak_eval as analysis
from scripts.fire_weak_cloud import layer
from scripts.fire_weak_signal import NEAR, RING, features, rank
from scripts.fire_satellite_match import MAX_SECONDS, grid_cell, _firms, _store

ORIGINAL = 'f2590eaafcc5bf5107b17451e9815caa6c6a653db48f5295b71f3d6cd6da020f'


def size_km2(projection, x, y):
    """Area of the local tangent parallelogram, not the burned surface."""
    lat, _ = projection.coordinates(x, y)

    def vector(a, b):
        lat1, lon1 = a
        lat2, lon2 = b
        return (6371*radians(lon2-lon1)*cos(radians(lat)), 6371*radians(lat2-lat1))

    u, v = vector(projection.coordinates(x-.5, y), projection.coordinates(x+.5, y))
    k, l = vector(projection.coordinates(x, y-.5), projection.coordinates(x, y+.5))
    return abs(u*l-v*k)


def reference(records, projection, spec, box):
    day, sat, _, first, last = spec
    points = defaultdict(list)
    for record in records:
        if (record[5] != day or record[7] != sat or not first <= record[6] <= last
                or record[14] != '0' or not 30 <= float(record[9]) <= 100):
            continue
        lat, lon = map(float, record[:2])
        x, y = grid_cell(projection, lat, lon)
        if not (box[0] <= x <= box[1] and box[2] <= y <= box[3]):
            continue
        time = datetime.strptime(day+record[6], '%Y-%m-%d%H%M').replace(tzinfo=timezone.utc)
        points[x, y].append(dict(lat=lat, lon=lon, at=time.isoformat(), frp=float(record[12]),
                                 scan=float(record[3]), track=float(record[4]), confidence=int(record[9])))
    groups = analysis.objects.groups(analysis._regions(points))
    return {(x, y): points[x, y] for group in groups if len(group) == 1 for _, x, y in group}


def _shortfall(grid, x, y):
    """Independent baseline and review gates. Keep all failures, even concurrent ones."""
    s, l = grid[x, y]
    near = [grid[x+i, y+j] for i, j in NEAR if (x+i, y+j) in grid]
    ring = [grid[x+i, y+j] for i, j in RING if (x+i, y+j) in grid]
    if len(near) < 8 or len(ring) < 56:
        return dict(reason='background_missing')
    max_idx = max(a-b for a, b in near)
    near_delta = s-l-median(a-b for a, b in near)
    near_sw = s-median(a for a, _ in near)
    excess = [s-median(a for a, _ in ring), s-l-median(a-b for a, b in ring)]
    failed = dict(b07=s < 310, gap=s-l < 10, cold=l <= 235, not_peak=s-l < max_idx,
                  low_local_gap=near_delta < 1.5, low_local_b07=near_sw < 1.5)
    return dict(failed=[k for k, v in failed.items() if v], local_delta=round(near_delta, 3),
                local_sw=round(near_sw, 3), ring_k=[round(v, 3) for v in excess])


def _row(base, scans, bands, cloud, points, x, y, nominated, pool):
    lat, lon, radius = analysis.replay._geometry(base, x, y)
    strongest = max(points, key=lambda p: p['frp'])
    offset = distance_m(lat, lon, strongest['lat'], strongest['lon'])
    final = list(scans.values())[-1]
    stamp = final[0][y][0]
    skew = [(stamp-datetime.fromisoformat(p['at'])).total_seconds() for p in points]
    if max(map(abs, skew)) > MAX_SECONDS:
        raise ValueError('扫描时间越界')
    item = dict(x=x, y=y, sources=points, utc=stamp.isoformat(), seconds=round(skew[points.index(strongest)], 3),
                frp=strongest['frp'], frp_sum=round(sum(p['frp'] for p in points), 2),
                modis_km2=round(strongest['scan']*strongest['track'], 3),
                ahi_km2=round(size_km2(base, x, y), 3), confidence=max(p['confidence'] for p in points),
                centre_m=round(offset, 2), radius_m=radius, **cloud(x, y, lat, lon))
    frame = analysis._frame(base, final, x, y)
    item.update(alert=frame['anomaly'] is True, quality=frame['quality'], b07=frame['bt07_k'],
                b13=frame['bt13_k'], nominated=(x,y) in nominated, pool=(x,y) in pool)
    if (x, y) not in final[1]:
        item['outcome'] = 'no_data'
        return item
    samples = [seg.value(x, y) for seg in bands]
    grids = [grid for _, grid in scans.values()]
    codes = [sample[0] for sample in samples]
    limits = [2**seg.calibration[2]-1 for seg in bands]
    item.update(dn=codes, limits=limits, rail=any(v in (0, top) for v, top in zip(codes, limits)),
                history=[g.get((x, y)) for g in grids], **_shortfall(final[1], x, y))
    item['adjacent_alert'] = any(analysis._frame(base, final, x+i, y+j)['anomaly'] is True
                              for i, j in NEAR if y+j in final[0])
    f = features(grids, x, y)
    item['weak'] = rank(f) if f else None
    if item['alert']:
        result = 'primary'
    elif item['nominated']:
        result = 'nominated'
    elif item['pool']:
        result = 'budget'
    elif not f:
        result = 'no_compact_peak'
    elif item['weak']['spatial'] < 4:
        result = 'weak_spatial'
    elif item['weak']['score'] < 4:
        result = 'weak_time'
    else:
        result = 'other_filter'
    item['outcome'] = result
    return item


def summarize(items):
    def group(key):
        return {str(k): [len(v), sum(x['alert'] for x in v), sum(x['pool'] for x in v)]
                for k in sorted({key(r) for r in items})
                for v in [[x for x in items if key(x) == k]]}
    return dict(total=len(items), outcomes=dict(Counter(r['outcome'] for r in items)),
                failures=dict(Counter(reason for r in items for reason in r.get('failed', []))),
                by_f_power=group(lambda v: 'low' if v['frp'] < 10 else 'mid' if v['frp'] < 30 else 'strong'),
                by_area=group(lambda v: v['modis_km2'] >= 2),
                by_count=group(lambda v: len(v['sources']) > 1),
                by_confidence=group(lambda v: v['confidence'] >= 80),
                by_time=group(lambda v: abs(v['seconds']) > 120),
                by_position=group(lambda v: v['centre_m'] >= 1000),
                by_mask=group(lambda v: v['mask'] if v['flag'] == 0 else -1),
                by_fraction=group(lambda v: 'absent' if v['fraction'] is None else 'clear'
                                  if v['fraction'] <= 20 else 'cloud' if v['fraction'] >= 80 else 'partial'))


def evaluate(previous, clouds, fresh, directory, download=False):
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    old = (fresh / 'holdout.json').read_bytes()
    if sha256(old).hexdigest() != ORIGINAL:
        raise ValueError('原留出结果与冻结记录不一致')
    source = json.loads(old)
    data = {}
    for spec in analysis.NEW:
        day, sat, slots, _, _ = spec
        base, scans = analysis._read(fresh, day, slots, False)
        cloud = layer(directory, clouds, day, slots[-1], sat, download)
        bands = [analysis.replay._read(fresh, dict(name=name, sha256=digest), int(name.split('_')[4][1:]), False)
                 for name, digest in sorted(analysis.HASHES.items())
                 if name.startswith(f"HS_H08_{day.replace('-', '')}_{slots[-1]}_")]
        if len(bands) != 2:
            raise ValueError('热红外波段不完整')
        points = reference(_firms(previous, f'modis_{day[:4]}_Australia.csv', False),
                           base.projection, spec, analysis.AREA)

        def selected(k):
            return {(p['x'], p['y']) for p in source[day]['queues'][k]['picks']}
        nominated, pool = selected('score'), selected('score_all')
        rows = [_row(base, scans, bands, cloud, points[x,y], x, y, nominated, pool)
                for x, y in sorted(points)]
        if (len(rows) != source[day]['primary']['single_total']
                or sum(r['alert'] for r in rows) != source[day]['primary']['single_hits']):
            raise ValueError('单格对照与原评分不一致')
        data[day] = rows
    return dict(rows=data, summary=summarize(sum(data.values(), [])))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='单格热源漏检分层核查')
    for name in ('previous', 'clouds', 'fresh', 'directory'):
        parser.add_argument(name, type=Path)
    parser.add_argument('--download', action='store_true')
    opts = parser.parse_args()
    result = evaluate(opts.previous, opts.clouds, opts.fresh, opts.directory, opts.download)
    _store(opts.directory / 'audit.json', json.dumps(result, sort_keys=True, allow_nan=False).encode())
    print(result['summary']['outcomes'])

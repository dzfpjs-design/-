"""Frozen nighttime detector and supplementary checks, entirely offline.

The FIRMS labels and independent MODIS cloud layer are used only for scoring.
"""
import argparse
from collections import Counter
from datetime import datetime
import json
from pathlib import Path
from statistics import median

from generic_agents.fire_thermal import ThermalSample, assess_series, distance_m
from scripts import fire_cloud_sources as sources
from scripts import fire_thermal_replay as replay
from scripts.fire_satellite_match import MAX_SECONDS, _firms, _store, grid_cell, select

# First area is the previously reviewed night miss. Other windows were
# designated by Terra time and geography before scoring HSD intensities.
CASES = (
    ('development', '2019-12-30', ('1240', '1250', '1300'), '1310', '1311',
     (3107, 3157, 4582, 4632), (3210, 3246, 4583, 4619)),
    ('comparison_1', '2020-01-01', ('1230', '1240', '1250'), '1258', '1259',
     (3074, 3110, 4507, 4543), (3224, 3260, 4504, 4540)),
    ('comparison_2', '2020-01-03', ('1220', '1230', '1240'), '1246', '1247',
     (3022, 3058, 4586, 4622), (3210, 3246, 4583, 4619)),
)


def spectral_support(grid, x, y):
    """Repeated relative excess is a review request only, never an alert."""
    centre = grid.get((x, y))
    if not centre or centre[0]-centre[1] < 20:
        return False
    delta = [pair[0]-pair[1] for dx in range(-5, 6) for dy in range(-5, 6)
             if max(abs(dx), abs(dy)) > 1 and (pair := grid.get((x+dx, y+dy)))]
    if len(delta) < 56:
        return False
    mid = median(delta)
    dispersion = 1.4826 * median(abs(v-mid) for v in delta)
    return centre[0]-centre[1]-mid >= max(6., 3.5*dispersion)


def supplemental(frame, cloud, quality, supports):
    """Observation quality and corroboration are not interchangeable."""
    flagged = cloud in (2, 3) and quality == 0
    old_gap = frame['quality'] == 'possibly_obscured'
    unresolved = frame['anomaly'] is not True
    return dict(alert=not unresolved, cold=old_gap, cloudy=old_gap or flagged,
                uncertain=unresolved and flagged and frame['quality'] == 'usable',
                revisit=unresolved and supports[-1] and sum(supports) >= 2)


def evaluate_box(base, scans, box, masks, cloud_fraction, *, coast=None):
    left, right, top, bottom = box
    for y in range(top, bottom+1):
        for x in range(left, right+1):
            lat, lon, radius = replay._geometry(base, x, y)

            def lookup(name):
                col, line = x-1, y-1
                return masks[name, col-col%200, line-line%200][line%200, col%200]

            if distance_m(lat, lon, float(lookup('Latitude')), float(lookup('Longitude'))) > 10:
                raise ValueError('云掩膜与热红外定位不一致')
            samples = [ThermalSample(
                satellite='Himawari-8', pixel=(x, y), observed_at=stamps[y][0],
                observed13_at=stamps[y][1], latitude=lat, longitude=lon,
                uncertainty_m=radius, grid=grid, satellite_longitude=base.projection[0])
                for stamps, grid in scans.values()]
            frame = assess_series(samples)[-1]
            if frame['daylight'] != 'night':
                raise ValueError('预选范围超出夜间')
            supports = [spectral_support(s.grid, x, y) for s in samples]
            cloud, quality = int(lookup('CloudMask')), int(lookup('CloudMaskQualFlag'))
            result = supplemental(frame, cloud, quality, supports)
            # Only after inference: consult the independent reference layers.
            if coast and lon - coast(lat) < .5:
                raise ValueError('无林火对照位置过于靠近海岸')
            yield dict(x=x, y=y, lat=lat, lon=lon, utc=frame['observed_at'], supports=supports,
                       b07=frame['bt07_k'], b13=frame['bt13_k'], quality=frame['quality'],
                       ecm=cloud, ecm_quality=quality, probability=round(float(lookup('CloudProbability')), 5),
                       mod06_pct=cloud_fraction(lat, lon), **result)


def summarize(data):
    return dict(cells=len(data), **{k: sum(r[k] for r in data)
                for k in ('alert', 'revisit', 'uncertain', 'cloudy', 'cold')},
                ecm=dict(Counter(str(r['ecm']) for r in data)),
                mod06_cloud=sum(r['mod06_pct'] is not None and r['mod06_pct'] >= 80 for r in data),
                mod06_clear=sum(r['mod06_pct'] is not None and r['mod06_pct'] <= 20 for r in data))


def evaluate(directory, previous, *, download=False, development=False):
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    coast = sources.east_coast(directory, download)
    output = {}
    for key, day, slots, first, last, area, control in CASES[:1] if development else CASES:
        tag = day.replace('-', '')
        hsd_dir = previous if key == 'development' else directory
        masks = sources.subset(directory, tag+slots[-1], download)
        cloud_fraction = sources.terra_cloud(directory, day, download)
        files = lambda slot, band: sources.hsd(tag, slot, band)
        combined = (area[0], control[1], min(area[2], control[2]), max(area[3], control[3]))
        base, scans, _, missing = replay._cell_inputs(hsd_dir, combined, files, slots, download)
        if missing:
            raise FileNotFoundError(missing[0])
        region = list(evaluate_box(base, scans, area, masks, cloud_fraction))
        ocean = list(evaluate_box(base, scans, control, masks, cloud_fraction, coast=coast))
        rows = _firms(previous, f'modis_{day[:4]}_Australia.csv', download)
        cells, _ = select(rows, day, 'Terra', first, last, base.projection, area)
        if not cells:
            raise ValueError('对照样本未能匹配有效火点')
        all_fires = {grid_cell(base.projection, float(r[0]), float(r[1])) for r in rows
                     if r[5] == day and first <= r[6] <= last and r[7] == 'Terra'}
        for row in region+ocean:
            points = cells.get((row['x'], row['y']), [])
            stamp = datetime.fromisoformat(row['utc'])
            if any(abs((stamp-t).total_seconds()) > MAX_SECONDS for t, _ in points):
                raise ValueError('对照样本超出时间范围')
            row['reference_count'] = len(points)
            row['adjacent'] = any((row['x']+dx, row['y']+dy) in all_fires
                                  for dx in range(-2, 3) for dy in range(-2, 3))
        if any(r['adjacent'] for r in ocean):
            raise ValueError('海面对照存在独立火点，请核实')
        groups = dict(positive=[r for r in region if r['reference_count']],
                      unconfirmed=[r for r in region if not r['adjacent']], ocean=ocean)
        for name, predicate in (('cloud', lambda v: v >= 80), ('clear', lambda v: v <= 20)):
            groups[name] = [r for r in region+ocean if r['mod06_pct'] is not None and predicate(r['mod06_pct'])]
        output[key] = dict(day=day, slots=list(slots), region=region, ocean=ocean,
                           stats={k: summarize(v) for k, v in groups.items()})
    return output


def main():
    parser = argparse.ArgumentParser(description='夜间热异常、云遮挡与无林火区域对照')
    parser.add_argument('directory', type=Path)
    parser.add_argument('previous', type=Path)
    parser.add_argument('--download', action='store_true')
    parser.add_argument('--development', action='store_true')
    args = parser.parse_args()
    args.previous.mkdir(parents=True, exist_ok=True, mode=0o700)
    result = evaluate(args.directory, args.previous, download=args.download, development=args.development)
    target = 'development.json' if args.development else 'comparison.json'
    _store(args.directory / target, json.dumps(result, allow_nan=False, sort_keys=True,
                                                separators=(',', ':')).encode())
    for key, case in result.items():
        print(key, case['stats']['positive'])


if __name__ == '__main__':
    main()

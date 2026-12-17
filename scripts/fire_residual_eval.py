"""Residual audit for fixed-cost night review. No downloads, publication, or live inputs."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path

from scripts import fire_neighborhood_data as data
from scripts import fire_neighborhood_eval as previous
from scripts import fire_residual_signal as signal
from scripts import fire_satellite_match as polar

VIIRS = ('2019-12-30', 'N', ('1450', '1500', '1510'), '1514', '1515')
DAY = ('2020-01-04', 'N', ('0330', '0340', '0350'), '0400', '0401')
METHODS = ('prior', 'centered', 'narrow', 'medium', 'broad', 'fitted', 'stable', 'isolated', 'corrected')


def train(paths):
    n, m, c, w = paths
    daily, history = {}, {}
    for spec in data.DEV:
        base, scans = data.read(n, m, c, w, spec)
        if not data.night(base, scans):
            raise ValueError('校准限夜间')
        labels, _, history[spec[0]] = data.controls(n, m, spec, base, scans)
        grid = data.compose(scans)
        points = previous.singles(labels)
        daily[spec[0]] = (signal.source.learn_day(grid, points), signal.calibration(grid, points))
    return daily, history


def model(training, day):
    import numpy as np
    daily, history = training
    kernels, offsets = zip(*(v for k, v in daily.items() if k != day))
    return (signal.source.template(kernels), np.median(np.stack(offsets), axis=0),
            previous.recurrent(history, day))


def queues(scored, active, original, fixed, *, night):
    if not night:
        return {key: ([], 0) for key in METHODS}
    pool = {p: s for p, s in scored.items() if p not in fixed}
    return {key: previous.equal_budget(pool, active, original, key) for key in METHODS}


def overpass(paths, spec, base, scans):
    n, m, c, _ = paths
    if spec != VIIRS:
        cells, raw, fixed = data.controls(n, m, spec, base, scans)
        return cells, raw, fixed, data.cloud_at(n, c, spec)
    day, platform, slots, first, last = spec
    rows = polar._firms(m, 'viirs-snpp_2019_Australia.csv', False)
    cells, _ = polar.select(rows, day, platform, first, last, base.projection, data.AREA)
    stamps = scans[slots[-1]][0]
    if not cells or any(abs((stamps[y][0]-stamp).total_seconds()) > polar.MAX_SECONDS
                        for (_, y), points in cells.items() for stamp, _ in points):
        raise ValueError('VIIRS 未覆盖或超时')
    raw, fixed = set(), set()
    for row in rows:
        if row[5] == day and row[7] == platform and first <= row[6] <= last:
            xy = polar.grid_cell(base.projection, float(row[0]), float(row[1]))
            raw.add(xy)
            if row[14] == '2':
                fixed.add(xy)
    # Never use a different instrument's daily composite as an exact cloud mask.
    return cells, raw, fixed, lambda lat, lon: None


def touched(labels, picked):
    groups = data.prior.objects.groups
    regions = data.prior._regions
    ref, sig = groups(regions(labels)), groups(regions(picked))
    pairs, _ = data.prior.objects.pair(ref, sig)
    return {i for i in pairs}


def reason(points, active, picks, blocked, scored):
    if points & (active | picks):
        return 'merged'
    above = {p for p in points if scored.get(p, {}).get('prior', 0.) > 0}
    if not above:
        return 'no_same_cell_candidate'
    available = above - blocked
    if not available:
        return 'historical_fixed_source'

    def independent(p, used):
        x, y = p
        return not any((x+dx, y+dy) in used for dx in (-1, 0, 1) for dy in (-1, 0, 1))

    available = {p for p in available if independent(p, active)}
    if not available:
        return 'near_primary'
    if not any(independent(p, picks) for p in available):
        return 'near_another_pick'
    return 'budget'


def residual(labels, groups, active, picks, revised, blocked, scored):
    regions = data.prior.objects.groups(data.prior._regions(labels))
    primary = touched(labels, active)
    before = touched(labels, active | picks)
    after = touched(labels, active | revised)
    rows = []
    for i, group in enumerate(regions):
        points = {(x, y) for _, x, y in group}
        cause = ('primary' if i in primary else 'old_review') if i in before else reason(
            points, active, picks, blocked, scored)
        rows.append(dict(cells=sorted(points), single=len(points) == 1,
                         weak=bool(points & groups['weak']),
                         weak_clear=bool(points & groups['weak_clear']),
                         before=i in before, after=i in after, reason=cause))
    return rows


def sample(paths, spec, training):
    n, m, c, w = paths
    day = spec[0]
    if spec in (VIIRS, DAY):
        base, scans = data.prior._read(m, day, spec[2], False)
    else:
        base, scans = data.read(n, m, c, w, spec)
    night = data.night(base, scans)
    if spec == DAY:
        if night:
            raise ValueError('白天对照时次错误')
        primary, _, _, count = data.prior.predict(base, scans, data.AREA)
        extra = queues({}, primary, [], set(), night=False)
        return dict(day=day, primary=len(primary), valid=count, added=sum(len(v[0]) for v in extra.values()))
    if not night:
        raise ValueError('缺少合格夜间扫描')
    template, offset, blocked = model(training, day)
    grid = data.compose(scans)
    active, original, count = data.baseline(base, scans, data.AREA)
    scored = signal.score(grid, data.AREA, template, offset)
    predictions = queues(scored, active, original, blocked, night=night)
    offshore, _, marine = data.baseline(base, scans, data.WATER)
    sea = signal.score(grid, data.WATER, template, offset)
    off = {k: len(signal.source.pick(sea, offshore, data.prior.weak.CAPACITY, k)) for k in METHODS}
    if spec in data.HOLDOUT:
        # Read only the frozen queue to verify parity. Never modify, train on or refit from it.
        reference = json.loads((n/'independent'/f'{day}.review.json').read_text())
        if predictions['prior'][0] != list(map(tuple, reference['picks']['guarded'])):
            raise ValueError(f'原队列重算不一致 {day}')
    labels, raw, fixed, cloud = overpass(paths, spec, base, scans)
    groups = previous.strata(labels, base, cloud)
    stats = {}
    for key, (picks, fallback) in predictions.items():
        pts = set(picks)
        if len(pts) != len(original) or pts & active:
            raise ValueError('选点重复或预算不一致')
        extra = data.prior.metrics(pts, labels, raw, fixed)
        total = data.prior.metrics(active | pts, labels, raw, fixed)
        stats[key] = dict(budget=len(pts), fallback=fallback, exact=extra['exact'], far=extra['far'],
                          fixed=extra['static'], groups=total['groups']['matched'], sea=off[key],
                          **{k: len(p & pts) for k, p in groups.items()})
    primary = data.prior.metrics(active, labels, raw, fixed)
    rows = residual(labels, groups, active, set(predictions['prior'][0]), set(predictions['corrected'][0]),
                    blocked, scored)
    return dict(day=day, offset=offset.tolist(), eligible=count, marine=marine, primary=primary,
                methods=stats, reference_groups=rows,
                picks={k: picks for k, (picks, _) in predictions.items()})


def aggregate(rows):
    def tally(values):
        counts = Counter()
        for item in values:
            counts.update(item)
        return dict(counts)

    refs = [r for scene in rows for r in scene['reference_groups']]
    sets = dict(all=refs, **{k: [r for r in refs if r[k]] for k in ('single', 'weak', 'weak_clear')})
    detail = {}
    for k, group in sets.items():
        old, new = (sum(r[field] for r in group) for field in ('before', 'after'))
        detail[k] = dict(references=len(group), old=old, new=new,
                         lost=sum(r['before'] and not r['after'] for r in group),
                         gained=sum(r['after'] and not r['before'] for r in group),
                         causes=dict(Counter(r['reason'] for r in group if not r['before'])))
    methods = {key: tally(scene['methods'][key] for scene in rows) for key in METHODS}
    primary = sum(scene['primary']['groups']['matched'] for scene in rows)
    return dict(primary=primary, ceiling=primary+methods['prior']['budget'], detail=detail, methods=methods,
                offshore=sum(scene['marine'] for scene in rows))


def main():
    parser = argparse.ArgumentParser()
    for key in ('out', 'neighborhood', 'polar', 'clouds', 'weak'):
        parser.add_argument(key, type=Path)
    parser.add_argument('--stage', choices=('development', 'later', 'cross'), required=True)
    args = parser.parse_args()
    paths = args.neighborhood, args.polar, args.clouds, args.weak
    if any(args.out.resolve().is_relative_to(p.resolve()) for p in paths):
        raise ValueError('输出目录必须与封存资料分开')
    os.umask(0o077)
    out = args.out/args.stage
    out.mkdir(parents=True, exist_ok=True)
    training = train(paths)
    cases = dict(development=data.DEV, later=data.HOLDOUT, cross=(VIIRS, DAY))
    rows = []
    for spec in cases[args.stage]:
        row = sample(paths, spec, training)
        (out/f'{spec[0]}.review.json').write_text(json.dumps(row, allow_nan=False))
        if spec != DAY:
            rows.append(row)
        print(spec[0], flush=True)
    totals = aggregate(rows)
    (out/'totals.json').write_text(json.dumps(totals, indent=2, allow_nan=False))
    print(totals['detail']['all'])


if __name__ == '__main__':
    main()

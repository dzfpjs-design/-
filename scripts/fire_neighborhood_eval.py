"""Offline comparison at equal review cost. No runtime alerts are changed."""
import argparse
from collections import Counter
from pathlib import Path
import json
import os

from scripts import fire_neighborhood_data as data
from scripts import fire_neighborhood_signal as signal


def singles(labels):
    return {(x, y) for g in data.prior.objects.groups(data.prior._regions(labels))
            if len(g) == 1 for _, x, y in g}


def learn(paths):
    n, m, c, w = paths
    result = {}
    history = {}
    for spec in data.DEV:
        base, scans = data.read(n, m, c, w, spec)
        if not data.night(base, scans):
            raise ValueError('仅支持夜间开发数据')
        labels, _, history[spec[0]] = data.controls(n, m, spec, base, scans)
        result[spec[0]] = signal.learn_day(data.compose(scans), singles(labels))
    return result, history


def recurrent(history, day):
    observations = Counter(p for k, points in history.items() if k < day for p in set(points))
    return {p for p, n in observations.items() if n >= 2}


def equal_budget(scores, active, old, method):
    """Keep unfilled slots at their old recommendation. Never create a duplicate."""
    proposed = signal.pick(scores, active, len(old), method)
    used = len(proposed)
    for x, y in old:
        if len(proposed) == len(old):
            break
        if all(max(abs(u-x), abs(v-y)) > 1 for u, v in proposed):
            proposed.append((x, y))
    if len(proposed) < len(old):
        return list(old), len(old)
    return proposed, len(old)-used


def propose(base, scans, stack, kernel, recurring):
    import numpy as np
    active, old, count = data.baseline(base, scans, data.AREA)
    scores = signal.candidates(stack, data.AREA, kernel)
    center = np.zeros((5, 5))
    center[2, 2] = 1.
    point = signal.candidates(stack, data.AREA, center)
    queues = dict(old=(old, 0),
                  point=equal_budget(point, active, old, 'blend'),
                  amplitude=equal_budget(scores, active, old, 'intensity'),
                  shape=equal_budget(scores, active, old, 'blend'),
                  guarded=equal_budget({p: s for p, s in scores.items() if p not in recurring},
                                       active, old, 'blend'))
    water, offshore, tested = data.baseline(base, scans, data.WATER)
    ocean = signal.candidates(stack, data.WATER, kernel)
    marine = dict(eligible=tested, active=len(water), old=len(offshore),
                  shape=len(signal.pick(ocean, water, data.prior.weak.CAPACITY, 'blend')))
    return active, queues, count, marine


def strata(labels, base, cloud):
    one = singles(labels)
    strengths = {p: max(frp for _, frp in labels[p]) for p in one}
    fractions = {p: cloud(*base.coordinates(*p)) for p in one}
    weak = {p for p in one if strengths[p] < 30}
    clear = {p for p in one if fractions[p] is not None and fractions[p] <= 20}
    unknown = {p for p in one if fractions[p] is None}
    return dict(single=one, weak=weak, clear=clear, weak_clear=weak & clear, unknown=unknown)


def scene(paths, spec, daily, download):
    n, m, c, w = paths
    day = spec[0]
    kernels, history = daily
    kernel = signal.template([v for k, v in kernels.items() if k != day])
    recurring = recurrent(history, day)
    base, scans = data.read(n, m, c, w, spec, download)
    if not data.night(base, scans):
        raise ValueError('不可使用白天时次')
    coast = data.prior.cloud.sources.east_coast(c, False)
    for x in range(data.WATER[0], data.WATER[1]+1):
        for y in range(data.WATER[2], data.WATER[3]+1):
            lat, lon = base.coordinates(x, y)
            if lon-coast(lat) < .5:
                raise ValueError('海面距离不足')
    active, queues, count, marine = propose(base, scans, data.compose(scans), kernel, recurring)
    # No current reference data, cloud products, or FRP enter candidate generation.
    labels, raw, fixed = data.controls(n, m, spec, base, scans, download)
    groups = strata(labels, base, data.cloud_at(n, c, spec, download))
    primary = data.prior.metrics(active, labels, raw, fixed)
    methods = {}
    for key, (picks, fallback) in queues.items():
        if len(set(picks)) != len(queues['old'][0]) or active.intersection(picks):
            raise ValueError('补查预算或主告警去重错误')
        extra = data.prior.metrics(picks, labels, raw, fixed)
        total = data.prior.metrics(active.union(picks), labels, raw, fixed)
        methods[key] = dict(budget=len(picks), fallback=fallback, exact=extra['exact'],
                            far=extra['far'], fixed=extra['static'], combined=total['groups']['matched'],
                            recurring=len(recurring.intersection(picks)),
                            **{k: len(p.intersection(picks)) for k, p in groups.items()})
    return dict(day=day, eligible=count, kernel=kernel.tolist(), marine=marine,
                primary=primary, reference=dict(cells=len(labels), **{k: len(p) for k, p in groups.items()}),
                methods=methods, picks={k: list(v[0]) for k, v in queues.items()},
                single_cells={k: sorted(p) for k, p in groups.items()})


def aggregate(rows):
    def tally(items):
        result = Counter()
        for item in items:
            result.update(item)
        return dict(result)
    return dict(reference=tally(row['reference'] for row in rows),
                marine=tally(row['marine'] for row in rows),
                primary=tally({k: v for k, v in row['primary'].items() if k != 'groups'} for row in rows),
                groups=tally(row['primary']['groups'] for row in rows),
                methods={key: tally(row['methods'][key] for row in rows) for key in rows[0]['methods']})


def main():
    parser = argparse.ArgumentParser()
    for key in ('directory', 'polar', 'clouds', 'weak'):
        parser.add_argument(key, type=Path)
    parser.add_argument('--stage', choices=['development', 'independent'], required=True)
    parser.add_argument('--download', action='store_true')
    args = parser.parse_args()
    paths = (args.directory, args.polar, args.clouds, args.weak)
    os.umask(0o077)
    out = args.directory / args.stage
    out.mkdir(exist_ok=True, parents=True)
    daily = learn(paths)
    rows = []
    for spec in data.HOLDOUT if args.stage == 'independent' else data.DEV:
        row = scene(paths, spec, daily, args.download)
        rows.append(row)
        (out/f'{spec[0]}.review.json').write_text(json.dumps(row, allow_nan=False))
        print(spec[0], row['methods']['shape']['budget'], flush=True)
    summary = aggregate(rows)
    (out/'totals.json').write_text(json.dumps(summary, allow_nan=False, indent=2))
    print(summary['methods']['shape'])


if __name__ == '__main__':
    main()

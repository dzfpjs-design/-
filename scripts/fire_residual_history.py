"""Research-only fusion with earlier external observations. Not a substitute for current imagery."""
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

from scripts import fire_neighborhood_data as data
from scripts import fire_neighborhood_signal as source
from scripts import fire_satellite_match as polar

STAGES = ('missing', 'cold', 'gap', 'ring', 'local', 'noise', 'short_lived', 'eligible')


def archive(n, m, projection):
    """Object dates are acquisition dates, not service availability timestamps."""
    index = defaultdict(set)
    for key in ('modis_2019', 'modis_2020', 'extra', 'viirs-snpp_2019', 'viirs-snpp_2020'):
        rows = (data._extra_firms(n, False) if key == 'extra'
                else polar._firms(m, key+'_Australia.csv', False))
        for row in rows:
            if row[14] not in ('0', '2') or row[5] > '2020-02-04':
                continue
            p = polar.grid_cell(projection, float(row[0]), float(row[1]))
            if not (data.AREA[0] <= p[0] <= data.AREA[1] and data.AREA[2] <= p[1] <= data.AREA[3]):
                continue
            if row[14] == '0':
                if row[7] == 'N' and row[9] not in ('n', 'h'):
                    continue
                if row[7] != 'N' and not 30 <= float(row[9]) <= 100:
                    continue
            when = datetime.strptime(row[5]+row[6], '%Y-%m-%d%H%M').replace(tzinfo=timezone.utc)
            index[p].add((when, row[7], row[14]))
    return index


def preceding(index, start, lag=24, exclude=None):
    """Strict chronological filter before using either positive or industrial observations."""
    if lag < 1/3:
        raise ValueError('历史记录不得包含当前配对时段')
    cutoff = start-timedelta(hours=lag)
    positives, locations = {}, set()
    for p, records in index.items():
        live = [r for r in records if start-timedelta(days=30) <= r[0] < cutoff and r[1] != exclude]
        vegetation = [r for r in live if r[2] == '0']
        if not vegetation:
            if len({(r[0].date(), r[1]) for r in live if r[2] == '2'}) >= 2:
                locations.add(p)
        elif max(r[0] for r in vegetation) >= start-timedelta(hours=72):
            positives[p] = max(r[0] for r in vegetation)
    return set(positives), locations


def thermal(patch, weights):
    """Current-frame response and stage reached by each reviewed cell."""
    import numpy as np
    w = weights.ravel()
    measures = source.measure(patch)
    current = []
    for channel, scale in [('s', 'ss'), ('matched', 'ms')]:
        local = measures[channel][-1]
        background = measures[scale][-1, :, 0]
        signal = local-np.median(local, axis=-1, keepdims=True)
        amplitude = np.sum(signal*w, axis=-1)
        energy = np.sum(signal**2, axis=-1)
        snr = amplitude/background
        fit = amplitude/np.sqrt(background**2+np.maximum(0., energy-amplitude**2)/8.)
        cosine = amplitude/np.sqrt(energy+background**2)
        current.append(np.stack((local[:, 12], snr, fit, cosine)))
    center, snr, fit, cosine = np.minimum(*current)
    strength = cosine*np.log1p(np.maximum(fit, 0.))
    stages = np.where(center <= 1., 4, np.where(snr <= 3., 5, 6))
    prior = source.responses(measures, weights)['blend']
    return prior, strength, np.where(prior > 0, 7, stages)


def inspect(grid, kernel):
    import numpy as np
    result = {}
    for xy, patch in source.patches(grid, data.AREA):
        prior, now, stage = thermal(patch, kernel)
        for i, (x, y) in enumerate(xy):
            result[int(x)+data.X0, int(y)+data.Y0] = (float(prior[i]), float(now[i]), int(stage[i]))
    return result


def stage_of(point, grid, inspected):
    import numpy as np
    if point in inspected:
        return inspected[point][-1]
    x, y = point[0]-data.X0, point[1]-data.Y0
    if not np.isfinite(grid[:, :, y-5:y+6, x-5:x+6]).all():
        return 0
    s, l = grid[-1, :, y, x]
    if s <= 255 or l <= 235:
        return 1
    if s-l < 1.5:
        return 2
    return 3


def audit(groups, grid, inspected):
    diagnostics = defaultdict(Counter)
    for group in groups:
        if group['reason'] != 'no_same_cell_candidate':
            continue
        points = [tuple(p) for p in group['cells']]
        index = max(stage_of(p, grid, inspected) for p in points)
        if index == 7:
            raise ValueError('候选诊断与原始同格证据冲突')
        nearby = any(inspected.get((x+i, y+j), (0.,))[0] > 0.
                     for x, y in points for i in (-1, 0, 1) for j in (-1, 0, 1))
        for key in ('all', 'single', 'weak', 'weak_clear'):
            if key == 'all' or group[key]:
                diagnostics[key][STAGES[index]] += 1
                diagnostics[key]['nearby_only'] += int(nearby)
    return {k: dict(v) for k, v in diagnostics.items()}


def fuse(inspected, prior, active, fixed, history, fraction=.25, *, sustained=False):
    """Replace at most the last fraction with current thermal + historical corroboration."""
    quota = int(len(prior)*fraction)
    keep = [x for x in prior if x not in fixed]
    first = keep[:max(0, len(prior)-quota)]
    pool = {p: {'current': now} for p, (_, now, code) in inspected.items()
            if code >= (7 if sustained else 6) and p in history and p not in fixed}
    new = source.pick(pool, set(active) | set(first), quota, 'current')
    selected = first + new
    backup = sorted((p for p, v in inspected.items() if v[0] > 0. and p not in fixed),
                    key=lambda p: (-inspected[p][0], p))
    for x, y in keep[len(first):]+backup:
        if len(selected) == len(prior):
            break
        if not any((x+i, y+j) in active or (x+i, y+j) in selected
                   for i in (-1, 0, 1) for j in (-1, 0, 1)):
            selected.append((x, y))
    if len(selected) != len(prior):
        return list(prior)
    return selected

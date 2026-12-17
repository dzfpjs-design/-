"""Nighttime triage only. Does not replace or suppress an existing alarm."""
from math import isfinite, sqrt
from statistics import median

RING = [(dx, dy) for dx in range(-5, 6) for dy in range(-5, 6) if max(abs(dx), abs(dy)) > 1]
NEAR = [(dx, dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1) if dx or dy]
CAPACITY = 20
MIN_SCORE = 4.0


def _valid(pair):
    return bool(pair and 120 <= pair[0] <= 500 and 120 <= pair[1] <= 400)


def _standardized(value, background):
    mid = median(background)
    scale = max(.75, 1.4826*median(abs(v-mid) for v in background))
    return (value-mid)/scale, value-mid


def compact(grid, x, y):
    """Pre-screen an isolated local maximum. Never approve a single scan."""
    pair = grid.get((x, y))
    if not _valid(pair):
        return False
    sw, lw = pair
    if sw < 265 or lw < 245 or sw-lw < 2:
        return False
    near = [grid.get((x+dx, y+dy)) for dx, dy in NEAR]
    if not all(map(_valid, near)):
        return False
    gaps = [s-l for s, l in near]
    return (sw-lw >= max(gaps) and sw-lw-median(gaps) >= 1.5
            and sw-median(s for s, _ in near) >= 1.5)


def features(grids, x, y):
    if len(grids) != 3 or not compact(grids[-1], x, y):
        return None
    centres = [grid.get((x, y)) for grid in grids]
    if not all(map(_valid, centres)):
        return None
    ring = []
    for dx, dy in RING:
        cells = [g.get((x+dx, y+dy)) for g in grids]
        if all(map(_valid, cells)):
            ring.append(cells)
    if len(ring) < 56:
        return None
    # Use exactly the same neighboring pixels in all three samples. A moving
    # common-mode thermal front should not look like local heating.
    sw, lw = zip(*centres)
    delta = [s-l for s, l in centres]
    gaps = [[s-l for s, l in series] for series in ring]
    z, excess = zip(*(_standardized(delta[t], [r[t] for r in gaps]) for t in range(3)))
    sw_z, sw_excess = _standardized(sw[2], [r[2][0] for r in ring])
    growth = [_standardized(delta[2]-delta[t], [r[2]-r[t] for r in gaps])[0] for t in (0, 1)]
    cooling = [_standardized(lw[2]-lw[t], [r[2][1]-r[t][1] for r in ring])[0] for t in (0, 1)]
    shoulder = [grids[-1].get((x+i, y+j)) for i in range(-2, 3) for j in range(-2, 3)
                if i or j]
    half = delta[-1]-.5*max(1.5, excess[-1])
    # Missing shoulders cannot be evidence for an isolated bright peak.
    spread = sum(not _valid(a) or a[0]-a[1] > half for a in shoulder)
    return dict(spread=spread, z=list(z), excess=list(excess), sw_z=sw_z, sw_excess=sw_excess,
                growth=growth, cooling=cooling, b07=sw[2], b13=lw[2], support=len(ring))


def rank(f):
    """Require present SW and spectral support plus persistence or local growth."""
    spatial = min(f['sw_z'], f['z'][-1])
    repeat = max(f['z'][:2])
    # A sudden drop at 10.4 microns can mimic 3.9 micron warming. Penalize
    # growth unless both earlier contrasts support it independently of cooling.
    rise = min(d+min(0., c) for d, c in zip(f['growth'], f['cooling']))
    score = min(spatial, max(repeat, rise))
    priority = sqrt(max(0., score)*max(0., repeat, rise)/(1+f['spread']))
    return dict(spatial=spatial, repeat=min(spatial, repeat), rise=rise, score=score, priority=priority)


def nominate(candidates, active, *, night, method='score', limit=CAPACITY):
    """The output is a separate queue of checks. No input is mutated."""
    if not night:
        return []
    order = sorted(candidates, key=lambda p: (-candidates[p][method], p))
    selected = []
    for x, y in order:
        score = candidates[x, y]['score' if method == 'priority' else method]
        if not isfinite(score) or not isfinite(candidates[x, y][method]) or score < MIN_SCORE:
            continue
        if any((x+dx, y+dy) in active or (x+dx, y+dy) in selected for dx, dy in NEAR+[(0, 0)]):
            continue
        selected.append((x, y))
        if limit is not None and len(selected) == limit:
            break
    return selected

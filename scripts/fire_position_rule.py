"""Frozen alternative locations for offline review. Never alters alarm status or confidence."""
from itertools import combinations
from types import SimpleNamespace

from generic_agents.smoke_sequence import _aligned, _box, _unit
from scripts.fire_aus_overlap import hints, within
from scripts.fire_extra_rule import small, MIN_IOU
from scripts.fire_fresh_source import require


def candidates(crops):
    """Keep a supported tiny plume even if a much larger box scores higher."""
    require(len(crops) == 4 and all(len(crop) == 3 for crop in crops), 'Incomplete views')
    require(all(_unit(p) and (box is None or _box(box)) for crop in crops for p, box in crop),
            'Invalid crop decision')
    large = []
    for tile, heads in enumerate(crops):
        active = [(k, p, b) for k, (p, b) in enumerate(heads) if p >= .05 and b]
        for (a, p, b), (c, q, d) in combinations(active, 2):
            if max(p, q) < .20 or not _aligned(b, d, MIN_IOU) or (small(b) and small(d)):
                continue
            if not within(tile, (b[0]+b[2]+d[0]+d[2])/4, (b[1]+b[3]+d[1]+d[3])/4):
                continue
            box = b if p >= q else d
            third = any(k not in (a, c) and _aligned(other, b, MIN_IOU) and _aligned(other, d, MIN_IOU)
                        for k, _, other in active)
            large.append((p*q, box, tile, third))
    large.sort(key=lambda v: -v[0])
    supported = [box for _, box, tile, third in large if third or any(
        i != tile and _aligned(box, other, MIN_IOU) for _, other, i, _ in large)]
    return dict(tiny=hints(crops)['same'], large=[item[1] for item in large], supported=supported)


def stable(previous, current, old_image, new_image):
    """Only real stamped seconds or a single consecutive ordinal within one window."""
    from generic_agents.smoke_fixed_view import landmarks, same_background
    from generic_agents.smoke_detector import _decode
    if (not previous or previous['id'] == current['id']
            or any(previous.get(k) != current.get(k) for k in ('group', 'window', 'camera'))
            or not current.get('group') or not current.get('camera')):
        return False
    if 'stamp' in current:
        eligible = ('stamp' in previous and 2 <= current['stamp']-previous['stamp'] <= 180)
    else:
        eligible = (current.get('window') is not None and 'frame' in previous
                    and current['frame'] == previous['frame']+1)
    if not eligible:
        return False
    a, b = [SimpleNamespace(**landmarks(_decode(jpg))) for jpg in (old_image, new_image)]
    return a.pixels_sha256 != b.pixels_sha256 and same_background(a, b)


def choices(crops, *, prior=None):
    """At most one review location. A prior is eligible only after the separate view check."""
    item = candidates(crops)
    boxes = item['large']
    first = item['tiny']
    spatial = first or next(iter(item['supported']), None)
    previous = (prior or {}).get('large', [])
    temporal = spatial or next((b for b in boxes if any(_aligned(b, p, MIN_IOU) for p in previous)), None)
    return item, dict(small=first, unrestricted=first or next(iter(boxes), None),
                      spatial=spatial, temporal=temporal)

"""Offline first-frame smoke review. Only past pictures can supply local change evidence."""
from io import BytesIO
from math import ceil, floor

import numpy as np
from PIL import Image

from scripts import fire_multibox_score as trial
from scripts.fire_onset import require

policy = trial.policy


def clears_crop(pair, windows, size):
    """A proposal is truncated if both witnesses touch the same internal crop limit.

    Use one source pixel of slack. The physical image border is not a tile seam.
    A pair containing a full-frame witness always passes this check.
    """
    def seams(item):
        edges = set()
        for i, (limit, coord) in enumerate(zip(windows[item.tile], item.box, strict=True)):
            length = size[i % 2]
            if 0 < limit < length and abs(coord * length - limit) <= 1.0:
                edges.add((i, limit))
        return edges
    return seams(pair[0]).isdisjoint(seams(pair[1]))


def local_change(delta, box):
    """Signed luminance change versus two flanks at the same height. None means unknown."""
    if delta is None:
        return None
    h, w = delta.shape
    x, y = floor(box[0]*w), floor(box[1]*h)
    r, b = ceil(box[2]*w), ceil(box[3]*h)
    width = r-x
    pad = ceil(width/4)
    if min(width, b-y) < 4 or x-pad-width < 0 or r+pad+width > w:
        return None
    center = delta[y:b, x:r]
    sides = (delta[y:b, x-pad-width:x-pad], delta[y:b, r+pad:r+pad+width])
    shift = float(np.median(center))
    # Do not attribute a uniform exposure jump or a moving cloud bank to a local plume.
    residuals = []
    for side in sides:
        median = float(np.median(side))
        mad = float(np.median(np.abs(side - median)))
        residuals.append((shift - median)/max(4., 3 * 1.4826 * mad))
    return bool(min(residuals) >= 1 or max(residuals) <= -1)


def difference(previous, meta, jpeg):
    if previous is None:
        return None
    old, before = previous
    if not (trial.pc.rule.stable(old, meta, before, jpeg) and trial.runtime.compatible(before, jpeg)):
        return None
    def grey(photo):
        with Image.open(BytesIO(photo)) as image:
            return np.asarray(image.convert("L"), dtype=np.int16)
    a, b = grey(before), grey(jpeg)
    return b-a if a.shape == b.shape else None


def rank(fixed, views, size, source, delta):
    """Never change a full-frame primary. The alternative lists are diagnostic only."""
    windows = trial.replay.parts.windows(source)
    items = list(policy.proposals(views, top=True))
    high = policy.candidates(items, strong=True)
    low = policy.candidates(items)
    def choose(pairs):
        return policy.pick(fixed, pairs, size, near=True)
    strong = choose(high)
    near = choose(low)
    refs = {(p.tile, p.model, p.rank): p for p in items}
    def clear(item):
        return clears_crop([refs[w] for w in item["witnesses"]], windows, source)
    def changed(item):
        return local_change(delta, item["box"])
    intact = [item for item in strong if clear(item)]
    priority = [item for item in intact if changed(item) is not False]
    # Reserve both supporting regions of every strong choice before adding any weaker pair.
    expanded = choose(high + [pair for pair in low
                              if clears_crop(pair, windows, source)
                              and local_change(delta, pair[0].box) is True])
    require(expanded[:len(strong)] == strong, "Supplement displaced a first-frame location")
    flags = [dict(truncated=not clear(x), change=changed(x)) for x in strong]
    return dict(primary=list(fixed), peak_strong=fixed+strong, peak_near=fixed+near,
                intact=fixed+intact, priority=fixed+priority, expanded=fixed+expanded), flags


def compare(rows, joins=None, results=None, originals=None):
    predictions, review = {}, {}
    previous = None
    for meta, peaks, raw in rows:
        key = meta["id"]
        require(key not in predictions, "Repeated camera frame")
        with Image.open(BytesIO(raw)) as image:
            size = image.size
        if results is None:
            source = trial.replay.controls.NATIVE
            views = [[dict(peak=head, proposals=[]) for head in view] for view in peaks]
        else:
            require(joins[key] == trial.digest(raw), "Detached image")
            output = results[joins[key]]
            source = output["input"]["size"]
            views = output["views"]
            drift = trial.drift(peaks, views)
            require(not any(drift[k] for k in ("different_score", "different_box", "changed_at_half")),
                    "Changed detector peaks")
        fixed = trial.baseline(peaks) if originals is None else originals[key]
        require(bool(fixed) == (peaks[0][0][0] >= .5), "Changed primary")
        # No matching pair can exist without two different models above the low threshold.
        maxima = sorted(max(h["peak"][0] for h in model) for model in zip(*views, strict=True))
        eligible = maxima[-1] >= .2 and maxima[-2] >= .05
        delta = difference(previous, meta, raw) if eligible else None
        choices, flags = rank(fixed, views, size, source, delta)
        predictions[key] = choices
        review[key] = dict(group=meta["group"], predecessor=previous[0]["id"] if delta is not None else None,
                           flags=flags)
        previous = meta, raw
    require(predictions and (joins is None or predictions.keys() == joins.keys()), "Missing camera frames")
    return predictions, review

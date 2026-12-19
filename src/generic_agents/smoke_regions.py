"""Image-space hints only. This module is shared with the isolated vision process."""
from .smoke_sequence import _box, _unit

MAX_EXTRA = 3


def distinct(a, b):
    if not a or not b:
        return False
    gap_x = max(a[0]-b[2], b[0]-a[2])
    gap_y = max(a[1]-b[3], b[1]-a[3])
    return max(gap_x, gap_y) >= .04 - 1e-12  # e.g. .47 - .43


def local(box):
    return (box[2]-box[0])*(box[3]-box[1]) < .15


def confirmed(box, peak, threshold, hints):
    """Reject malformed or ambiguous side data without discarding the main photo."""
    first = _box(box)
    if (not first or not _unit(peak) or not _unit(threshold) or not threshold
            or not isinstance(hints, list) or not 1 <= len(hints) <= MAX_EXTRA):
        return []
    boxes = [first]
    for item in hints:
        if not isinstance(item, dict) or set(item) != {'score', 'box'}:
            return []
        score, other = item['score'], _box(item['box'])
        if (not _unit(score) or not max(.5,threshold) <= score <= peak or not other or not local(other)
                or not all(distinct(other, b) for b in boxes)):
            return []
        boxes.append(other)
        peak = score
    return hints


def extra_boxes(values, first, threshold, coordinates):
    """Bound the number of NMS candidates and the size of the worker message."""
    import numpy as np

    cutoff = max(.5,threshold)
    scores = values[0,4]
    indices = np.flatnonzero(scores >= cutoff-.0001)
    ranked = indices[np.argsort(-scores[indices], kind='stable')[:128]]
    boxes = [first]
    extra = []
    boundary = False
    for i in ranked:
        other = coordinates(values[0,:4,i])
        if not other or not local(other) or not all(distinct(other, b) for b in boxes):
            continue
        score = float(scores[i])
        if abs(score-cutoff) <= .0001:
            # Both sides of the threshold require a reference check under Core ML.
            boundary = True
        if score >= cutoff:
            extra.append(dict(box=list(other), score=score))
            boxes.append(other)
        if len(extra) == MAX_EXTRA:
            return extra, boundary
    return extra, boundary

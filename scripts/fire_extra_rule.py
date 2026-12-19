"""Frozen offline comparison. A small agreement is a review suggestion only."""
from generic_agents.smoke_sequence import _aligned

MAX_AREA = 0.0025
MIN_IOU = 0.25
WINDOW = 720
MIN_AGE = 120


def small(box):
    if not box or len(box) != 4:
        return False
    x, y, u, v = box
    return 0 <= x < u <= 1 and 0 <= y < v <= 1 and (u-x)*(v-y) <= MAX_AREA


def agrees(a, b):
    return small(a) and small(b) and _aligned(a, b, MIN_IOU)


def propose(row, prior):
    """Use only same-view earlier exposures. Never alter existing decisions."""
    if any(p['stamp'] >= row['stamp'] or p['stream'] != row['stream'] for p in prior):
        raise ValueError('History from a different camera or the future')
    available = row['good'] and not (row['alarm'] or row['follow'] or row['weak'] or row['cue'])
    pair = available and agrees(row['box'], row['other'])
    cross = pair and agrees(row['big'], row['aux']) and agrees(row['box'], row['big']) and agrees(
        row['other'], row['aux'])
    repeated = 0
    if cross:
        repeated = len({p['stamp'] for p in prior
                        if MIN_AGE <= row['stamp']-p['stamp'] <= WINDOW and p['good']
                        and agrees(p['box'], p['other']) and agrees(p['box'], row['box'])})
    return dict(pair=pair, cross=cross, screened=cross and repeated < 2, repeated=repeated)

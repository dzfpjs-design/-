"""Check a fixed view and a unique spatial match. Never label a physical fire."""
from math import isfinite
from statistics import correlation

from .fire_sparse import background, same_scene
from .fire_poll_area import _near, _scene
from .smoke_sequence import _aligned, _box


def compatible(left: bytes, right: bytes) -> bool:
    """Allow a change in exposure only when the textured background stays put."""
    if left == right:
        return False
    try:
        a, b = background(left), background(right)
        if not a or not b or a[0] != b[0] or not _near(_scene(left), _scene(right)):
            return False
        if same_scene(a, b):
            return True
        first, second = a[1].tobytes(), b[1].tobytes()
        return (abs(sum(first)-sum(second)) <= 24*len(first)
                and correlation(first, second) >= .975)
    except (OSError, TypeError, ValueError, OverflowError):
        return False


def pairs(before, after, seconds):
    """Return zero-based pairs only when both boxes have a unique counterpart."""
    from .industry_incidents import VIDEO_GAP
    if (type(seconds) not in (int, float) or not isfinite(seconds)
            or not 0 < seconds <= VIDEO_GAP.total_seconds()):
        return []
    a, b = [list(map(_box, group)) for group in (before, after)]
    if not all(a+b):
        return []
    # A box that straddles two locations is ambiguous even if it clears the
    # 50% threshold on one side. Reject the pair rather than pick a winner.
    overlap = [(i,j) for i, x in enumerate(a) for j, y in enumerate(b) if _aligned(x,y,0)]
    return [(i,j) for i,j in overlap if _aligned(a[i], b[j], .5)
            and sum(1 for k,l in overlap if k==i or l==j)==1]

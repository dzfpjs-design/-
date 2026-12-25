"""Verify a return against the original view, without aligning or replacing any photo."""
from datetime import datetime
from hashlib import sha256

from . import fire_fixed_edges as grid


def _cells(base, current):
    """Same signed gradients at the same pixels. Used only alongside ORB geometry."""
    import numpy as np

    left, right = base.sum((1, 2)), current.sum((1, 2))
    shared = (base & current).sum((1, 2))
    return ((shared >= 45) & (shared >= .55 * np.maximum(left, right))
            & (2 * shared >= .60 * (left + right)))


def origin(jpeg):
    profile = grid._signature(jpeg)
    return dict(base=grid._pack(profile), cells=_cells(profile, profile).tolist())


def retain(reference, jpeg):
    """Only retain edge cells present throughout initial acquisition."""
    import numpy as np

    cells = _cells(grid._read(reference['base']), grid._signature(jpeg))
    return dict(base=reference['base'], cells=(cells & np.asarray(reference['cells'], bool)).tolist())


def _spread(xy):
    import numpy as np

    if len(xy) < 18:
        return False
    width, height = np.ptp(xy, axis=0)
    cells = {(int(x)//100, int(y)//78) for x, y in xy}
    return width >= 290 and height >= 124 and len(cells) >= 6 and len({x for x,_ in cells}) >= 3


def aligned(points, pairs, view, good):
    """Estimate motion from all mutual pairs, including displaced ones.

    The transform can veto a recovery. It never changes coordinates for
    evidence. A small zoom may keep many central matches within five pixels.
    """
    if len(good) < 18:
        return []
    return _registered(points, pairs, view, good, distance=40, minimum=.55, movement=4)


def _registered(points, pairs, view, good, *, distance, minimum, movement):
    import cv2
    import numpy as np

    matches = [(m.queryIdx, m.trainIdx) for m in pairs if m.distance <= distance]
    if len(matches) < 18:
        return []
    src, dst = zip(*matches)
    source, target = points[list(src)], view.points[list(dst)]
    transform, mask = cv2.estimateAffinePartial2D(
        source, target, method=cv2.RANSAC, ransacReprojThreshold=2., maxIters=150)
    if transform is None or not np.isfinite(transform).all() or mask.sum() < minimum * len(src):
        return []
    corners = np.array([[0,0], [579,0], [0,309], [579,309]], dtype=float)
    moved = corners @ transform[:,:2].T + transform[:,2]
    if np.max(np.linalg.norm(moved - corners, axis=1)) > movement:
        return []
    aligned_ids = {src[i] for i in np.flatnonzero(mask)}
    keep = sorted(aligned_ids.intersection(good))
    return keep if _spread(points[keep]) else []


def stationary(state, points, pairs, view, good, jpeg):
    """Corroborate a borderline lock against its unmodified initial reference.

    Never use this path to clear a pending movement, establish a new reference,
    or recover after loss. Both geometry and signed edges must agree.
    """
    import numpy as np

    reference = state.get('return_origin')
    if (not reference or not state.get('ready') or len(good) < 12 or
            any(state.get(k) for k in ('transition', 'guarded', 'lost', 'aligning', 'reentry'))):
        return False
    close = []
    for m in pairs:
        if m.distance <= 50:
            delta = points[m.queryIdx] - view.points[m.trainIdx]
            if delta @ delta <= 9:
                close.append(m.queryIdx)
    if len(close) < 24:
        return False
    anchors = _registered(points, pairs, view, close, distance=50, minimum=.70, movement=2.5)
    if len(anchors) < 20 or len(set(anchors).intersection(good)) < 12:
        return False
    initial = np.asarray(reference['cells'])
    if initial.shape != (60,) or initial.dtype != bool:
        return False
    base, current = grid._read(reference['base']), grid._signature(jpeg)
    if grid.obstructed(base.sum((1, 2)), current.sum((1, 2))):
        return False
    overlap = initial & _cells(base, current)
    return bool(overlap.sum() >= max(18, .45 * initial.sum()) and grid._distributed(overlap)
                and overlap.reshape(6,10)[1:5,2:8].sum() >= 6)


def recover(state, points, pairs, view, good, now, jpeg):
    """Require the same original landmarks and contour regions across distinct frames."""
    import numpy as np

    run = state.pop('reentry', {})
    reference = state.get('return_origin')
    if not reference:
        return
    anchors = aligned(points, pairs, view, good)
    if not anchors:
        return
    profile = grid._signature(jpeg)
    image = sha256(profile.tobytes()).hexdigest()
    if image in run.get('seen', ()):
        return
    initial = np.asarray(reference['cells'])
    if initial.shape != (60,) or initial.dtype != bool:
        raise ValueError('Invalid reference cells')
    overlap = initial & _cells(grid._read(reference['base']), profile)

    def supported(mask):
        return (mask.sum() >= max(12, initial.sum() / 3)
                and mask.reshape(6, 10)[1:5, 2:8].sum() >= 3 and grid._distributed(mask))

    if not supported(overlap):
        return
    if run:
        common = sorted(set(anchors).intersection(run['anchors']))
        shared = overlap & np.asarray(run['cells'], bool)
        if _spread(points[common]) and supported(shared):
            anchors, overlap = common, shared
        else:
            run = {}
    seen = (run.get('seen', []) + [image])[-32:]
    since = run.get('since', now.isoformat())
    age = (now - datetime.fromisoformat(since)).total_seconds()
    # A sparse but spatially broad consensus needs a longer baseline.
    frames, seconds = (3, .5) if len(anchors) >= .25 * len(points) else (4, .75)
    if state.get('guarded') and len(anchors) < max(48, .25 * len(points)):
        return
    if len(seen) >= frames and age >= seconds:
        return anchors
    state['reentry'] = dict(since=since, seen=seen, anchors=anchors, cells=overlap.tolist())

"""Development experiment. No alert, dispatch, deduplication or evidence authority.

Estimate only small translations supported by separated lower-field textures.
The full-frame keypoint vote can track clouds instead of terrain. PTZ metadata
and an uninterrupted authorized fixed view remain independent preconditions.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from math import hypot

import cv2
import numpy as np

from generic_agents.smoke_sequence import _aligned, _box, SmokeFrame
from generic_agents.smoke_detector import _broad, _judge


@dataclass(frozen=True, eq=False)
class Terrain:
    shape: tuple[int, int]
    gray: np.ndarray


@dataclass(frozen=True)
class Shift:
    dx: float
    dy: float
    tiles: int


def prepare(image: np.ndarray) -> Terrain:
    if (not isinstance(image, np.ndarray) or image.ndim != 3 or image.shape[2] != 3 or
            image.dtype != np.uint8 or min(image.shape[:2]) < 128 or
            max(image.shape[:2]) > 8192 or image.size > 72_000_000):
        raise ValueError('Expected bounded BGR image')
    small = cv2.resize(image, (640, 360), interpolation=cv2.INTER_AREA)
    return Terrain(image.shape[:2], cv2.cvtColor(small, cv2.COLOR_BGR2GRAY))


def _offset(a, b, x, y):
    """Unique, textured patch match. Search outside allowed motion to detect pans."""
    patch = b[y-17:y+17, x-31:x+31]
    if cv2.meanStdDev(patch)[1].item() < 3.0:
        return None
    surface = cv2.matchTemplate(a[y-27:y+27, x-41:x+41], patch, cv2.TM_CCOEFF_NORMED)
    _, peak, _, (i, j) = cv2.minMaxLoc(surface)
    if peak < .86 or i in (0, 20) or j in (0, 20):
        return None
    surface[max(0, j-2):j+3, max(0, i-2):i+3] = -1
    if cv2.minMaxLoc(surface)[1] > peak-.025:
        return None
    return i-10, j-10


def estimate(current: Terrain, prior: Terrain) -> Shift | None:
    """Past to current translation in the 640×360 comparison grid, never chained."""
    a, b = current.gray, prior.gray
    if prior.shape != current.shape or np.array_equal(a, b):
        return None
    matches = []
    for r, y in enumerate((196, 248, 300)):
        for c, x in enumerate((86, 242, 398, 554)):
            pair = _offset(a, b, x, y)
            if pair is None:
                continue
            dx, dy = pair
            back = _offset(b, a, x+dx, y+dy)
            if back and hypot(dx+back[0], dy+back[1]) <= 1:
                matches.append((dx, dy, c, r))
    if len(matches) < 6:
        return None
    x, y = map(float, np.median([m[:2] for m in matches], axis=0))
    if hypot(x, y) > 2:
        return None
    good = [(c, r) for dx, dy, c, r in matches if hypot(dx-x, dy-y) <= 1]
    cols = {c for c, _ in good}
    if (len(good) < max(6, .8*len(matches)) or len(cols) < 3 or not {0, 3} <= cols or
            len({r for _, r in good}) < 2):
        return None
    return Shift(x, y, len(good))


def transport(box, shift, sign=1):
    if box is None:
        return None
    return _box(tuple(x + sign*d for x, d in zip(box, (shift.dx/640, shift.dy/360)*2, strict=True)))


def supplemental(current: SmokeFrame, prior: SmokeFrame, shift: Shift):
    """Only evaluate a new review after ordinary review, identity and continuity checks."""
    if (not .2 <= current.score < .5 or prior.score < .2 or
            current.box is None or prior.box is None or _broad(current.box) or _broad(prior.box) or
            hypot(shift.dx, shift.dy) > 2 or shift.tiles < 6):
        return False
    moved = transport(prior.box, shift)
    other = transport(prior.second_box, shift)
    if (moved is None or transport(current.box, shift, -1) is None or
            (prior.second_box and other is None) or
            (current.second_box and transport(current.second_box, shift, -1) is None)):
        return False
    if prior.score < .5 and _aligned(current.box, prior.box, .90):
        return False
    aligned = replace(prior, box=moved, second_box=other)
    return _judge(current, (aligned,), .5)['follow_up']

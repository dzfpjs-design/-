"""Fixed-view reference estimates from strictly earlier, aligned development exposures."""

from collections import deque
from functools import lru_cache

import cv2
import numpy as np

from scripts import fire_plume_quality_replay as prior
from scripts.fire_refine_data import checked, read, require

site = prior.data.site
# Duration in seconds, with a gap between the current short window and older history.
BANDS = ((240, 480), (540, 780), (840, 1080))
GAP = 150


def earlier(past, now):
    """One genuine exposure per band. Never fill a missing band by duplicating a frame."""
    chosen = []
    for lo, hi in BANDS:
        candidates = [
            (abs(2 * (now - t) - lo - hi), t, i) for t, i in past if lo <= now - t <= hi
        ]
        if not candidates:
            return []
        chosen.append(min(candidates)[-1])
    return chosen


def windows(rows):
    plan = [None] * len(rows)
    require(len({r["watch"] for r in rows}) == len(rows))
    for indices in site.batches(rows):
        history = deque()
        for i in indices:
            r = rows[i]
            stamp = r["stamp"]
            if history:
                t, last = history[-1]
                require(t < stamp)
                if stamp - t > GAP or any(
                    rows[last].get(k) != r.get(k) for k in ("size", "site", "event")
                ):
                    history.clear()
            while history and stamp - history[0][0] > BANDS[-1][1]:
                history.popleft()
            plan[i] = earlier(history, stamp)
            history.append((stamp, i))
    require(all(r is not None for r in plan))
    return plan


def shift(now, old):
    for attempt in (site.align_map, site.stationary, site.anchored):
        matrix = attempt(now, old)
        if matrix is not None:
            require(
                np.isfinite(matrix).all() and np.array_equal(matrix[:, :2], np.eye(2))
            )
            return matrix
    return None


def local(frame):
    # Suppress frame-wide exposure and haze changes without treating a dark plume as bright.
    return cv2.subtract(frame, cv2.blur(frame, (81, 81)), dtype=cv2.CV_16S)


def contrast(now, prior_values, noise):
    """Signed deviation. A site with a variable past has less weight than a static site."""
    a, b, c = prior_values
    lo = cv2.min(a, cv2.min(b, c))
    hi = cv2.max(a, cv2.max(b, c))
    center = a + b + c - lo - hi
    residual = cv2.blur(now - center, (3, 3)).astype(np.float32)
    spread = cv2.blur(hi - lo, (7, 7)).astype(np.float32)
    value = 128 + residual * (32 / (noise + spread * 0.5))
    return np.clip(np.rint(value), 0, 255).astype(np.uint8)


def inject(image, current, past):
    """Retain the two most recent registered luminance planes and replace two older ones."""
    require(len(past) == 3 and image.dtype == np.uint8 and image.shape == site.SHAPE)
    matrices = [shift(current[1], p[1]) for p in past]
    if any(m is None for m in matrices):
        return "unaligned"
    w, h = site.W, site.H
    # A reflected or empty edge is not a valid measurement. Keep the short input there.
    offsets = np.array([m[:, 2] for m in matrices])
    pad = (np.max(np.abs(offsets), axis=0) + 5).astype(int)
    require(np.all(pad * 2 < [w, h]))
    inner = np.s_[pad[1] : h - pad[1], pad[0] : w - pad[0]]
    for source, dest, noise in ((0, 6, 4.0), (2, 7, 3.0)):
        aligned = [
            cv2.warpAffine(local(p[source]), m, (w, h))
            for p, m in zip(past, matrices, strict=True)
        ]
        image[:, :, dest][inner] = contrast(local(current[source]), aligned, noise)[
            inner
        ]
    return "extended"


class Camera:
    """Build each exposure from its own camera; index access can resume in any order."""

    def __init__(self, args, name):
        path, suffix, rows, meta, old = prior.data.split(*args, name)
        self.refs = prior.data.sources(rows, meta, old)
        self.long = windows(rows)
        self.rows, self.meta, self.old = rows, meta, old
        self.items = None
        if name in prior.data.DEV:
            key = prior.data.references(args[3], "mps")[2][name]
            self.items = read(args[4] / "cache" / name, "features", key)["items"]

        @lru_cache(64)
        def load(i):
            r = rows[i]
            raw = checked(path / (r["digest"] + suffix), r["watch"])
            return site.geometry(raw, r["size"])

        self.load = load

    def frame(self, i):
        current = self.load(i)
        state = prior.reason(self.meta[i])
        if state != "ok":
            y, _, color = current
            image = np.full(site.SHAPE, 128, dtype=np.uint8)
            image[:, :, :4] = np.stack(
                (y, color, site.delta(y, cv2.blur(y, (11, 11)), 4.0), site.detail(y)),
                axis=2,
            )
            return image, state
        arr, modes = site.features(current, [self.load(j)[:2] for j in self.refs[i]])
        require(arr is not None and modes == self.meta[i][1])
        if self.items is not None:
            require(site.checksum(arr.tobytes()) == self.items[i]["array"])
        if not self.long[i]:
            return arr, "short"
        return arr, inject(arr, current, [self.load(j) for j in self.long[i]])

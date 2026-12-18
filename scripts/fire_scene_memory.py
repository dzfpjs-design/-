"""Find new small features against the preceding history of this camera only."""
from collections import deque
import cv2
import numpy as np

from scripts.fire_native_windows import displacement

WIDTH = 512
HISTORY = 12
MINIMUM = 5
SIDES = (3, 7, 15, 29)
LIMIT = 20


def bands(gray):
    """Local detail at four scales. Constant exposure offsets drop out."""
    plane = gray.astype(np.float32)
    blur = [cv2.blur(plane, (s, s)) for s in SIDES + (59,)]
    return cv2.merge([a - b for a, b in zip(blur, blur[1:])])


def register(gray, bank):
    pts = cv2.goodFeaturesToTrack(gray, 160, .006, 10)
    if pts is None:
        return []
    result = []
    for stamp, key, image, details in reversed(bank):
        shift = displacement(gray, image, pts)
        if shift is None:
            # A break in the view cannot be bridged with older background.
            break
        if np.max(np.abs(shift)) > .08:
            matrix = np.float32([[1, 0, shift[0]], [0, 1, shift[1]]])
            details = cv2.warpAffine(details, matrix, gray.shape[::-1], borderMode=cv2.BORDER_REPLICATE)
        result.append((stamp, key, details))
    return result


def innovation(detail, history):
    """Estimate per-pixel normal variation from older frames. Hold the nearest out."""
    older = [item[2] for item in history[1:]]
    if len(older) < MINIMUM - 1:
        raise ValueError('Insufficient camera history')
    mean = np.zeros_like(detail)
    moment = np.zeros_like(detail)
    for past in older:
        cv2.accumulate(past, mean)
        cv2.accumulateSquare(past, moment)
    n = len(older)
    mean /= n
    recent = history[0][2] - mean
    # Pool nearby variances to avoid tiny denominators at single pixels.
    variance = np.maximum(moment / n - cv2.multiply(mean, mean), 0)
    std = cv2.sqrt(.5 * (variance + cv2.blur(variance, (5, 5))) + .64)
    delta = detail - mean
    return cv2.divide(delta, std), delta, recent, std


def describe(detail, history):
    z, delta, recent, std = innovation(detail, history)
    h, w = z.shape[:2]
    magnitude = cv2.absdiff(z, np.zeros_like(z))
    planar = cv2.split(magnitude)
    peak = cv2.max(cv2.max(planar[0], planar[1]), cv2.max(planar[2], planar[3]))
    background = cv2.blur(peak, (63, 63))
    # Preserve isolated peaks even when another area is undergoing a broad change.
    heat = peak / (1. + background)
    local = (cv2.dilate(heat, np.ones((13, 13), np.uint8)) == heat) & (heat > .6)
    local[:6] = local[-6:] = False
    local[:, :6] = local[:, -6:] = False
    y, x = np.nonzero(local)
    if not x.size:
        return []
    idx = np.argsort(-heat[y, x], kind='stable')[:LIMIT]
    x, y = x[idx], y[idx]
    a = magnitude[y, x]
    best = a.argmax(axis=1)
    sign = np.sign(delta[y, x, best])[:, None]
    # Neither frame numbers nor camera identities or absolute image locations
    # are provided to the fitted ranker.
    values = [heat[y, x, None], background[y, x, None], sign, a,
              sign * delta[y, x], sign * recent[y, x], std[y, x],
              sign * (detail[y, x] - delta[y, x]),
              sign * (delta[y, x] - recent[y, x]) / std[y, x]]
    for radius in (2, 5, 10, 20):
        xx = np.clip(x[:, None] + radius * np.array([-1, 0, 1, -1, 1, -1, 0, 1]), 0, w-1)
        yy = np.clip(y[:, None] + radius * np.array([-1, -1, -1, 0, 0, 1, 1, 1]), 0, h-1)
        ring = z[yy, xx] * sign[:, None]
        values.extend([ring.mean(1), ring.min(1), ring.max(1)])
    values = np.concatenate(values, axis=1)
    if not np.isfinite(values).all():
        raise ValueError('Invalid novelty descriptor')
    return [dict(center=[float((u+.5)/w), float((v+.5)/h)], features=features.tolist())
            for u, v, features in zip(x, y, np.round(values, 5), strict=True)]


class Scene:
    def __init__(self):
        self.bank = deque(maxlen=HISTORY)
        self.stream = None

    def observe(self, channel, stamp, key, gray):
        if gray.ndim != 2 or gray.dtype != np.uint8 or gray.shape[1] != WIDTH:
            raise ValueError('Expected one grayscale view')
        if (self.stream != channel or (self.bank and
                (not 30 <= stamp-self.bank[-1][0] <= 150 or
                 self.bank[-1][2].shape != gray.shape or any(t[1] == key for t in self.bank)))):
            self.bank.clear()
        self.stream = channel
        while self.bank and stamp-self.bank[0][0] > 840:
            self.bank.popleft()
        view = bands(gray)
        refs = register(gray, self.bank) if len(self.bank) >= MINIMUM else []
        state = 'warmup' if len(self.bank) < MINIMUM else 'unstable'
        peaks = []
        if len(refs) >= MINIMUM:
            state = 'ready'
            peaks = describe(view, refs)
        self.bank.append((stamp, key, gray.copy(), view))
        return dict(key=key, state=state, refs=[v[1] for v in refs], peaks=peaks)

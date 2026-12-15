"""Offline candidate scoring for co-registered, bitemporal RGB windows.

For use in the vision environment only. The caller supplies a reviewed set of
numeric coefficients and its calibration for the acquisition domain. This
module loads no models, labels or imagery. Never interpret a blank mask as
confirmation of unchanged land cover. Reject unaligned inputs upstream.
"""
from dataclasses import dataclass
from typing import Mapping

import cv2
import numpy as np


@dataclass(frozen=True)
class Calibration:
    domain: str
    radii: tuple[int, int, int]
    threshold: float
    min_region: int


@dataclass(frozen=True)
class Review:
    scores: np.ndarray
    mask: np.ndarray
    repeated_frame: bool


_SHAPES = {
    'mu': (92,), 'sigma': (92,),
    'w0': (92, 32), 'b0': (32,),
    'w1': (32, 16), 'b1': (16,),
    'w2': (16, 1), 'b2': (1,),
}


def _validate(before, after, valid, params, calibration, domain):
    if (not isinstance(calibration, Calibration) or not isinstance(domain, str)
            or not domain.strip() or calibration.domain != domain):
        raise ValueError('calibration domain mismatch')
    radii = calibration.radii
    if (type(radii) is not tuple or len(radii) != 3
            or not all(type(r) is int and 1 <= r <= 32 for r in radii)
            or not radii[0] < radii[1] < radii[2]
            or type(calibration.threshold) not in (float, int)
            or not 0 < calibration.threshold < 1
            or type(calibration.min_region) is not int or calibration.min_region < 1):
        raise ValueError('invalid calibration')
    if (not all(isinstance(x, np.ndarray) and x.dtype == np.uint8 for x in (before, after))
            or before.ndim != 3 or before.shape[2] != 3 or before.shape != after.shape
            or not isinstance(valid, np.ndarray) or valid.dtype != np.bool_ or valid.shape != before.shape[:2]
            or min(valid.shape) < 2 * max(radii) + 1 or max(valid.shape) > 4096
            or valid.size > 2048 * 2048 or not valid.any()):
        raise ValueError('expected aligned RGB bytes and a non-empty common validity mask')
    if not isinstance(params, Mapping) or set(params) != set(_SHAPES):
        raise ValueError('unexpected coefficient keys')
    for key, shape in _SHAPES.items():
        arr = params[key]
        if (not isinstance(arr, np.ndarray) or arr.shape != shape or arr.dtype != np.float32
                or not np.isfinite(arr).all() or np.abs(arr).max() > 1e4):
            raise ValueError('invalid model parameters')
    if (params['sigma'] < 1e-6).any():
        raise ValueError('invalid input scale')


def _features(a, b, valid, radii):
    def colors(image):
        red, green, blue = image.astype(np.float32).transpose(2, 0, 1) / 255
        # Visible chromatic contrasts; these are not near-infrared indices.
        return np.stack([red, green, blue, (green-red)/(green+red+0.05),
                         (green-blue)/(green+blue+0.05)], axis=2)

    ca, cb = colors(a), colors(b)
    base = np.concatenate([ca, cb, cb-ca, np.abs(cb-ca)], axis=2)
    s, t = ca[:, :, :3].mean(2), cb[:, :, :3].mean(2)
    extra = np.stack([s*s, t*t, s*t], axis=2)
    signals = np.concatenate([base, extra], axis=2)
    keep = valid.astype(np.float32)[:, :, None]
    signals *= keep
    matrix = [base]
    for radius in radii:
        window = (2*radius + 1,)*2
        density = cv2.blur(keep, window, borderType=cv2.BORDER_REFLECT_101)
        q = cv2.blur(signals, window, borderType=cv2.BORDER_REFLECT_101)
        q /= np.maximum(density[:, :, None], 1e-6)
        mean_a = q[:, :, :3].mean(2)
        mean_b = q[:, :, 5:8].mean(2)
        std_a = np.sqrt(np.maximum(q[:, :, 20]-mean_a*mean_a, 0))
        std_b = np.sqrt(np.maximum(q[:, :, 21]-mean_b*mean_b, 0))
        corr = (q[:, :, 22]-mean_a*mean_b)/(std_a*std_b+1e-4)
        matrix.extend((q[:, :, :20], np.stack([std_a, std_b, std_b-std_a, corr], axis=2)))
    return np.concatenate(matrix, axis=2)


def _support(a, b, valid):
    """Suppress weak, isolated residuals consistent with drift or brightness.

    RGB byte tolerance and neighborhood sizes were investigated on medium
    resolution imagery. These can hide subtle changes. Do not extrapolate to
    other radiometries or ground sampling distances without re-evaluation.
    """
    aa, bb = a.astype(np.int16), b.astype(np.int16)
    h, w = valid.shape
    delta = np.rint(np.clip(np.median((bb-aa)[valid], axis=0), -16, 16)).astype(np.int16)
    padded = np.pad(aa+delta, ((1, 1), (1, 1), (0, 0)), mode='edge')
    vm = np.pad(valid, 1, mode='constant')
    different = valid.copy()
    for y in range(3):
        for x in range(3):
            near = np.max(np.abs(padded[y:y+h, x:x+w] - bb), axis=2) <= 10
            different &= ~(near & vm[y:y+h, x:x+w])
    # A cloud/no-data boundary can hide the only matching pixel. Do not
    # count such unsupported residuals toward neighborhood evidence.
    complete = cv2.erode(valid.astype(np.uint8), np.ones((3, 3), np.uint8))
    different &= complete.astype(bool)
    return cv2.blur(different.astype(np.float32), (5, 5), borderType=cv2.BORDER_REFLECT_101) >= .2


def _scores(a, b, valid, params, radii):
    out = np.full(valid.shape, np.nan, np.float32)
    h, w = valid.shape
    radius = max(radii)
    # Use a halo around each block. Means, standard deviations, and local
    # cross-correlation require the same neighbors across block boundaries.
    for y in range(0, h, 192):
        for x in range(0, w, 256):
            dst = np.s_[y:y+192, x:x+256]
            if not valid[dst].any():
                continue
            y0, x0 = max(0, y-radius), max(0, x-radius)
            ext = np.s_[y0:y+192+radius, x0:x+256+radius]
            data = _features(a[ext], b[ext], valid[ext], radii)
            data = data[y-y0:y-y0+192, x-x0:x-x0+256]
            z = np.clip((data[valid[dst]]-params['mu'])/params['sigma'], -6, 6)
            for n in range(3):
                z = z @ params['w'+str(n)] + params['b'+str(n)]
                if n < 2:
                    np.maximum(z, 0, out=z)
            out[dst][valid[dst]] = 1/(1+np.exp(-np.clip(z[:, 0], -25, 25)))
    return out


def review_pair(before: np.ndarray, after: np.ndarray, valid: np.ndarray, *,
                params: Mapping[str, np.ndarray], calibration: Calibration, domain: str) -> Review:
    """Score an aligned window. NaN denotes invalid pixels. Scores are not calibrated probabilities."""
    _validate(before, after, valid, params, calibration, domain)
    identical = np.array_equal(before[valid], after[valid])
    score = _scores(before, after, valid, params, calibration.radii)
    score[valid & ~_support(before, after, valid)] = 0
    if not np.isfinite(score[valid]).all():
        raise ValueError('invalid model output')
    raw = (score >= calibration.threshold).astype('uint8')
    _, objects, stats, _ = cv2.connectedComponentsWithStats(raw, connectivity=8)
    keep = stats[:, cv2.CC_STAT_AREA] >= calibration.min_region
    keep[0] = False
    return Review(score, keep[objects], identical)

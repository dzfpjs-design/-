"""Offline localization study on a fixed PlumeNet tensor, without reference labels.

Keep the winning heatmap cell and confidence unchanged. Other local peaks
are diagnostics only. The neighboring regressors can refine a box because
fire_pair_model.loss also trains them to point to the object's center.
"""

import math

import cv2
import numpy as np
import torch

from scripts.fire_pair_model import ANCHOR, STRIDE, best


def _neighbors(values):
    """Maximum of the eight *other* cells, with no wrapping at borders."""
    h, w = values.shape
    padded = np.pad(values, 1, constant_values=-np.inf)
    high = np.full_like(values, -np.inf)
    for y in range(3):
        for x in range(3):
            if (x, y) != (1, 1):
                np.maximum(high, padded[y:y + h, x:x + w], out=high)
    return high


def _peaks(heat):
    high = _neighbors(heat)
    keep = heat >= high
    ids = np.flatnonzero(keep)
    if np.any(heat == high):
        # Adjacent maxima necessarily have the same logit. Remove whole
        # plateaus touching a higher cell, including flat background around
        # a single peak. Keep only the first row-major cell of each survivor.
        _, components = cv2.connectedComponents(keep.astype(np.uint8), connectivity=8)
        boundary = keep & (heat == _neighbors(np.where(keep, -np.inf, heat)))
        labels, first = np.unique(components.ravel()[ids], return_index=True)
        first = first[~np.isin(labels, components[boundary])]
        ids = ids[np.sort(first)]
    # Sort logits before the sigmoid, even when both scores saturate to 1.
    return ids[np.argsort(-heat.ravel()[ids], kind='stable')[:20]]


def _box(x, y, w, h, dx, dy, sw, sh):
    # Match the center and log-size bounds of fire_pair_model.best.
    cx = (x + .5 + max(-.5, min(.5, float(dx)))) / w
    cy = (y + .5 + max(-.5, min(.5, float(dy)))) / h
    rw = math.exp(max(-4., min(4., float(sw)))) * ANCHOR / (2 * w * STRIDE)
    rh = math.exp(max(-4., min(4., float(sh)))) * ANCHOR / (2 * h * STRIDE)
    return [max(0., cx - rw), max(0., cy - rh), min(1., cx + rw), min(1., cy + rh)]


def _prediction(frame, index):
    _, h, w = frame.shape
    y, x = divmod(int(index), w)
    logit, *params = frame[:, y, x].tolist()
    return dict(score=1 / (1 + math.exp(max(-60., min(60., -logit)))),
                box=_box(x, y, w, h, *params))


def _vote(frame, index, fallback):
    _, h, w = frame.shape
    y, x = divmod(int(index), w)
    center = frame[1:, y, x].astype(np.float64)
    if np.any(np.abs(center[2:]) > 4):
        return fallback

    # Offsets are relative to the predicting cell. Clamping to half a cell
    # before projection would make a neighbor unable to vote across its edge.
    top, left = max(0, y - 1), max(0, x - 1)
    patch = frame[1:, top:y + 2, left:x + 2]
    iy, ix = np.indices(patch.shape[1:])
    ix, iy = ix.ravel() + left - x, iy.ravel() + top - y
    votes = patch.reshape(4, -1).T.astype(np.float64)
    votes[:, 0] += ix
    votes[:, 1] += iy
    # Allow a quarter cell of projection error beyond the winning cell.
    # Reject a neighbor predicting a different scale (over a factor of two).
    valid = ((ix != 0) | (iy != 0)) & (np.abs(votes[:, :2]) <= .75).all(1)
    valid &= (np.abs(votes[:, 2:]) <= 4).all(1)
    valid &= (np.abs(votes[:, 2:] - center[2:]) <= math.log(2.)).all(1)
    votes = votes[valid]
    if len(votes) < 2:
        return fallback

    # Require a strict majority of the eligible neighbors to agree with
    # their median to 1/4 cell in both axes and sqrt(2) in each side length.
    tolerance = [.25, .25, math.log(2.) / 2, math.log(2.) / 2]
    strong = (np.abs(votes - np.median(votes, axis=0)) <= tolerance).all(1)
    if strong.sum() * 2 <= len(votes):
        return fallback
    center[:2] = center[:2].clip(-.5, .5)
    estimate = np.median(np.vstack((center, votes[strong])), axis=0)
    return _box(x, y, w, h, *estimate)


def decode(output):
    """Return plain, voted and up to 20 spatial peaks per N×5×H×W tensor row."""
    if (not isinstance(output, torch.Tensor) or not output.is_floating_point()
            or output.layout != torch.strided or output.ndim != 4 or output.shape[1] != 5
            or min(output.shape[2:]) < 1):
        raise ValueError('Expected a floating N x 5 x H x W detector tensor')
    if not len(output):
        return []
    # One transfer per batch. Use the same tie and reduction rules on CPU and MPS.
    dtype = torch.float64 if output.dtype == torch.float64 else torch.float32
    raw = output.detach().to(device='cpu', dtype=dtype).contiguous()
    frames = raw.numpy()
    if not np.isfinite(frames).all():
        raise ValueError('Non-finite detector output')
    rows = []
    for frame, plain in zip(frames, best(raw), strict=True):
        ids = _peaks(frame[0])
        voted = dict(score=plain['score'], box=_vote(frame, ids[0], plain['box'].copy()))
        peaks = [_prediction(frame, i) for i in ids]
        rows.append(dict(plain=plain, voted=voted, peaks=peaks))
    return rows

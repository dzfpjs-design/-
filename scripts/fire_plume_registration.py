"""Bounded background registration for offline plume recovery on a 480 x 320 grid."""

import cv2
import numpy as np

from scripts import fire_site_data as site
from scripts.fire_refine_data import require

WIDTH, HEIGHT = site.W // 2, site.H // 2
SHAPE = (HEIGHT, WIDTH)
CORNERS = np.array(
    [[0, 0], [0, HEIGHT - 1], [WIDTH - 1, 0], [WIDTH - 1, HEIGHT - 1]], np.float32
)
CENTRE = np.array([(WIDTH - 1) / 2, (HEIGHT - 1) / 2], np.float32)


def points(image):
    # Cap each region independently so a textured moving foreground cannot own the fit.
    selected = []
    for y in range(0, HEIGHT, 80):
        for x in range(0, WIDTH, 80):
            found = cv2.goodFeaturesToTrack(
                image[y + 6 : y + 74, x + 6 : x + 74], 9, 0.025, 9
            )
            if found is not None:
                selected.append(found[:, 0] + [x + 6, y + 6])
    return (
        np.concatenate(selected).astype(np.float32)
        if selected
        else np.empty((0, 2), np.float32)
    )


def project(matrix, xy):
    return xy @ matrix[:, :2].T + matrix[:, 2]


def fit(now, old):
    p = points(old)
    if len(p) < 16:
        return None, "texture"
    args = dict(winSize=(21, 21), maxLevel=3)
    q, status, err = cv2.calcOpticalFlowPyrLK(old, now, p, None, **args)
    if q is None:
        return None, "motion"
    back, reverse, residual = cv2.calcOpticalFlowPyrLK(now, old, q, None, **args)
    if back is None:
        return None, "motion"
    good = (
        (status[:, 0] == 1)
        & (reverse[:, 0] == 1)
        & (err[:, 0] < 16)
        & (residual[:, 0] < 16)
        & (np.linalg.norm(back - p, axis=1) < 0.85)
        & (q[:, 0] >= 6)
        & (q[:, 0] < WIDTH - 6)
        & (q[:, 1] >= 6)
        & (q[:, 1] < HEIGHT - 6)
    )
    if good.sum() < max(14, len(p) * 0.20):
        return None, "tracks"
    a, b = p[good], q[good]
    matrix, mask = cv2.estimateAffinePartial2D(
        a,
        b,
        method=cv2.RANSAC,
        ransacReprojThreshold=1.25,
        maxIters=600,
        confidence=0.997,
        refineIters=10,
    )
    if matrix is None or not np.isfinite(matrix).all():
        return None, "motion"
    stable = (mask[:, 0] > 0) & (np.linalg.norm(project(matrix, a) - b, axis=1) <= 1.25)
    if stable.sum() < max(14, len(a) * 0.58):
        return None, "consensus"
    span = np.ptp(a[stable], axis=0)
    cells = np.unique((a[stable] // 80).astype(int), axis=0)
    if len(cells) < 6 or span[0] < 0.5 * WIDTH or span[1] < 0.38 * HEIGHT:
        return None, "spread"
    # Reject large PTZ moves even when a rigid transform can be estimated.
    scale = np.linalg.norm(matrix[:, 0])
    angle = abs(np.arctan2(matrix[1, 0], matrix[0, 0]))
    edge = np.linalg.norm(project(matrix, CORNERS) - CORNERS, axis=1).max()
    if not (0.966 <= scale <= 1.034 and angle <= np.deg2rad(2.5) and edge <= 24):
        return None, "extent"
    return matrix.astype(np.float32), "ok"


def tiles(now, old, matrix):
    # Check pixels across the frame, independently of the subset used for fitting.
    aligned = cv2.warpAffine(old, matrix, (WIDTH, HEIGHT))
    valid = cv2.warpAffine(np.full_like(old, 255), matrix, (WIDTH, HEIGHT)) == 255

    def grid(image):
        return image.reshape(8, 40, 12, 40).transpose(0, 2, 1, 3).reshape(8, 12, 1600)

    a, b = [grid(frame.astype(np.float32)) for frame in (now, aligned)]
    da, db = a - a.mean(2, keepdims=True), b - b.mean(2, keepdims=True)
    sa, sb = da.std(2), db.std(2)
    eligible = grid(valid).all(2) & (np.maximum(sa, sb) >= 5)
    supported = (
        eligible
        & (np.minimum(sa, sb) >= 4)
        & ((da * db).mean(2) >= 0.82 * sa * sb)
        & (np.abs(a - b).mean(2) < 17)
    )
    yy, xx = np.nonzero(supported)
    return bool(
        len(xx) >= max(13, eligible.sum() * 0.40)
        and len(set(zip(xx // 4, yy // 4, strict=True))) >= 4
        and np.ptp(xx) >= 6
        and np.ptp(yy) >= 4
    )


def estimate(now, old):
    require(now.shape == old.shape == SHAPE and now.dtype == old.dtype == np.uint8)
    matrix, state = fit(now, old)
    if matrix is None:
        return None, state
    if not tiles(now, old, matrix):
        return None, "background"
    scale = float(np.linalg.norm(matrix[:, 0]))
    angle = float(np.rad2deg(np.arctan2(matrix[1, 0], matrix[0, 0])))
    shift = float(np.linalg.norm(project(matrix, CENTRE) - CENTRE))
    if abs(scale - 1) > 0.005 or abs(angle) > 0.3:
        mode = "similarity"
    elif shift > 1:
        mode = "translation"
    else:
        mode = "stable"
    # pyrDown places each low-resolution sample on an even pixel.
    matrix[:, 2] *= 2
    return matrix, mode


def warp(y, old, matrix):
    size = (site.W, site.H)
    aligned = cv2.warpAffine(old, matrix, size)
    valid = cv2.warpAffine(np.full_like(old, 255), matrix, size) == 255
    # Newly exposed pixels supply no temporal residual and cannot host a proposal.
    aligned[~valid] = y[~valid]
    return aligned, valid


def recover(current, previous):
    require(len(previous) == 3)
    y, small, color = current
    modes = []
    aligned = []
    common = np.ones(y.shape, bool)
    for image, reference in previous:
        matrix, mode = estimate(small, reference)
        modes.append(mode)
        if matrix is None:
            return dict(modes=modes, state="rejected"), None, None
        before, valid = warp(y, image, matrix)
        aligned.append(before)
        common &= valid
    texture = site.detail(y)
    output = np.dstack(
        [
            y,
            color,
            site.delta(y, cv2.blur(y, (11, 11)), 4.0),
            texture,
            *[site.normalize(y, v) for v in aligned],
            site.delta(texture, site.detail(aligned[-1]), 12.0),
        ]
    )
    output[~common, 4:] = 128
    return (
        dict(modes=modes, state="recovered", coverage=float(common.mean())),
        output,
        common,
    )


def visible(mask, box):
    x, y, right, bottom = box
    require(
        mask.shape == (site.H, site.W) and 0 <= x < right <= 1 and 0 <= y < bottom <= 1
    )
    return bool(
        mask[
            int(y * site.H) : int(np.ceil(bottom * site.H)),
            int(x * site.W) : int(np.ceil(right * site.W)),
        ].all()
    )

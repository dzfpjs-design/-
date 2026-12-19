"""Learn signed plume templates, with a matched unwhitened control.

The filters propose boxes. No template gets a camera identifier or a score from
the existing detector. Fitting uses only the designated development samples.
"""

import cv2
import numpy as np

from scripts.fire_patch_history import SIZE
from scripts.fire_prior_cues import require
from scripts.fire_ring_replay import background

K = 9
SCALES = (1.5, 2.5, 4, 6.5, 10, 16, 26)
RATIO = 1.35
LIMIT = 6
SEED = 731901
ARMS = ("direct", "whitened")
HALF = K // 2
GRID = np.arange(K, dtype=np.float32) - HALF
XX, YY = np.meshgrid(GRID, GRID)
CORE = (np.abs(XX) <= 2) & (np.abs(YY) <= 2)
RIM = (np.abs(XX) >= 3) | (np.abs(YY) >= 3)


def plane(image):
    return (image[:, :, 0].astype(np.float32) - 128) / 32


def pyramid(array):
    for scale in SCALES:
        width, height = round(SIZE[0] / (scale * RATIO)), round(SIZE[1] / scale)
        yield cv2.resize(array, (width, height), interpolation=cv2.INTER_AREA)


def crop(array, box):
    x, y, r, b = box
    require(0 <= x < r <= 1 and 0 <= y < b <= 1)
    cx, cy = (x + r) / 2, (y + b) / 2
    # Match a marked area to four cells in both directions.
    xs = (cx + XX * ((r - x) / 4)) * SIZE[0] - 0.5
    ys = (cy + YY * ((b - y) / 4)) * SIZE[1] - 0.5
    patch = cv2.remap(array, xs, ys, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
    contrast = patch[CORE].mean() - patch[RIM].mean()
    patch -= patch.mean()
    return patch.ravel() / max(np.linalg.norm(patch), 0.1), float(contrast)


def filters(examples, covariance, whiten):
    """Reject a constant field and normalize for the expected noise response."""
    require(len(examples) == 2 and covariance.shape == (K * K, K * K))
    require(np.isfinite(covariance).all() and np.allclose(covariance, covariance.T))
    regularized = 0.85 * covariance + np.eye(K * K) * max(
        1.0e-6, 0.15 * np.trace(covariance) / (K * K)
    )
    kernels = []
    for signal in examples:
        target = signal.astype(np.float64) - signal.mean()
        require(np.isfinite(target).all() and np.linalg.norm(target) > 1.0e-7)
        if whiten:
            target = np.linalg.solve(regularized, target)
        target -= target.mean()
        target /= np.sqrt(target @ regularized @ target)
        kernels.append(target.reshape(K, K))
    return np.array(kernels, dtype=np.float32)


def learn(rows, load):
    rng = np.random.default_rng(SEED)
    background_ids = background(rows)
    moments = [np.zeros((K * K, K * K), np.float64) for _ in SCALES]
    examples = [[], []]
    weights = [[], []]
    n = 0
    for i, r in enumerate(rows):
        if not r["target"] or (i not in background_ids and not r["box"]):
            continue
        image = load(i)
        if image is None:
            continue
        signal = plane(image)
        if i in background_ids:
            n += 1
            for j, a in enumerate(pyramid(signal)):
                ys, xs = rng.integers([0, 0], np.array(a.shape) - K + 1, size=(96, 2)).T
                patches = np.lib.stride_tricks.sliding_window_view(a, (K, K))[
                    ys, xs
                ].reshape(-1, K * K)
                patches = patches.astype(np.float64)
                patches -= patches.mean(axis=1, keepdims=True)
                moments[j] += patches.T @ patches / len(patches)
        else:
            require(r["t"] >= 0)
            patch, change = crop(signal, r["box"])
            sign = int(change > 0)
            examples[sign].append(patch)
            weights[sign].append(4 if r["t"] <= 60 else 1)
    require(n >= 20 and min(map(len, examples)) >= 10)
    means = [
        np.average(a, axis=0, weights=w) for a, w in zip(examples, weights, strict=True)
    ]
    banks = {
        arm: np.stack([filters(means, c / n, arm == "whitened") for c in moments])
        for arm in ARMS
    }
    return banks, dict(background=n, signed_examples=list(map(len, examples)))


def collect(response, angle, scale, sign):
    """Keep separated local maxima of each polarity at each scale."""
    high = cv2.dilate(response, np.ones((5, 5), np.uint8))
    ys, xs = np.where((response == high) & (response > 0))
    inside = (
        (xs >= HALF)
        & (ys >= HALF)
        & (xs < response.shape[1] - HALF)
        & (ys < response.shape[0] - HALF)
    )
    xs, ys = xs[inside], ys[inside]
    if not len(xs):
        return np.empty((0, 8), np.float32)
    ix = np.argsort(-response[ys, xs], kind="stable")[:LIMIT]
    x, y = xs[ix], ys[ix]
    height, width = response.shape
    return np.column_stack(
        (
            (x + 0.5) / width,
            (y + 0.5) / height,
            np.full(len(ix), 4 / width),
            np.full(len(ix), 4 / height),
            response[y, x],
            angle[y, x],
            np.full(len(ix), scale),
            np.full(len(ix), sign),
        )
    ).astype(np.float32)


def probes(signal, banks):
    results = {arm: [] for arm in ARMS}
    for j, a in enumerate(pyramid(signal)):
        # The local energy penalty limits the effect of a large moving cloud boundary.
        energy = np.maximum(0, cv2.blur(a * a, (K, K)) - cv2.blur(a, (K, K)) ** 2)
        divisor = np.sqrt(0.18 + energy)
        for arm in ARMS:
            for k, kernel in enumerate(banks[arm][j]):
                value = cv2.filter2D(a, cv2.CV_32F, kernel)
                results[arm].append(collect(value / divisor, value, j, k))
    return {arm: np.vstack(items) for arm, items in results.items()}


def descriptors(image, anchors):
    """Measure contrast, attenuation and local shape at the proposed position."""
    x, y, w, h, _, _, _, sign = anchors.T
    polarity = sign * 2 - 1
    xs = ((x[:, None, None] + (w[:, None, None] / 4) * XX) * SIZE[0] - 0.5).reshape(
        -1, K
    )
    ys = ((y[:, None, None] + (h[:, None, None] / 4) * YY) * SIZE[1] - 0.5).reshape(
        -1, K
    )
    patch = cv2.remap(image, xs, ys, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
    patch = patch.reshape(-1, K, K, 4).astype(np.float32)
    z, now, old, noise = np.moveaxis(patch, 3, 0)
    z = (z - 128) / 32
    delta = now - old
    aligned = z * polarity[:, None, None]
    columns = [anchors]
    for a in (aligned, delta, noise, now, old):
        c, s = a[:, CORE], a[:, RIM]
        columns.extend(
            (
                c.mean(1),
                s.mean(1),
                c.mean(1) - s.mean(1),
                c.std(1),
                s.std(1),
                (c.std(1) + 0.1) / (s.std(1) + 0.1),
                c.max(1) - s.max(1),
                c.min(1) - s.min(1),
            )
        )
    for m in (CORE, RIM):
        p, q = old[:, m], now[:, m]
        columns.extend(
            (
                (q.std(1) + 1) / (p.std(1) + 1),
                ((p - p.mean(1, keepdims=True)) * q).mean(1) / (p.var(1) + 1),
            )
        )
    for side in (1, 2, 3):
        mask = (np.abs(XX) <= side) & (np.abs(YY) <= side)
        v = aligned[:, mask]
        pos = np.maximum(0, v - aligned[:, RIM].mean(1, keepdims=True))
        p = pos / (pos.sum(1, keepdims=True) + 0.01)
        columns.extend([pos.mean(1), pos.max(1), (v > 0).mean(1)])
        for axis in (XX, YY):
            columns.extend([(p * axis[mask]).sum(1), (p * axis[mask] ** 2).sum(1)])
    output = np.column_stack(columns).astype(np.float32)
    require(np.isfinite(output).all())
    return output


def detect(image, banks):
    anchors = probes(plane(image), banks)
    sizes = [len(anchors[k]) for k in ARMS]
    if not sum(sizes):
        return {k: None for k in ARMS}
    values = descriptors(image, np.vstack([anchors[k] for k in ARMS]))
    return {
        k: (v if len(v) else None)
        for k, v in zip(ARMS, np.split(values, np.cumsum(sizes)[:-1]), strict=True)
    }

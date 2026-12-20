"""One exposure at a time. Uses only public development-camera proposal metadata."""

from collections import deque

import numpy as np

from generic_agents.smoke_sequence import _box, _unit

SPATIAL = 19
HISTORY = 14


def _logit(x):
    bound = np.clip(x, 1e-5, 1 - 1e-5)
    return np.log(bound) - np.log1p(-bound)


def _iou(a, b):
    extent = (np.minimum(a[..., 2:], b[..., 2:]) - np.maximum(a[..., :2], b[..., :2])).clip(0)
    common = extent[..., 0] * extent[..., 1]
    total = (a[..., 2] - a[..., 0]) * (a[..., 3] - a[..., 1]) + (b[..., 2] - b[..., 0]) * (
        b[..., 3] - b[..., 1]
    )
    return common / np.maximum(1e-16, total - common)


def _read(picks):
    if not isinstance(picks, list) or len(picks) > 20:
        raise ValueError("Expected a bounded list of plume candidates")
    values = []
    for pick in picks:
        if (
            not isinstance(pick, dict)
            or type(pick.get("valid")) is not bool
            or not _unit(pick.get("score"))
            or not _unit(pick.get("source"))
            or not _box(pick.get("original"))
            or not _box(pick.get("box"))
        ):
            raise ValueError("Invalid plume candidate")
        values.append([*pick["original"], *pick["box"], pick["source"], pick["score"], pick["valid"]])
    return np.asarray(values, dtype=np.float64).reshape(-1, 11)


def _spatial(values):
    # The two geometries share a detector score. They are alternatives, never
    # independent corroboration. The model can choose the less confident head.
    boxes = values[:, :8].reshape(-1, 4)
    lengths = np.maximum(boxes[:, 2:] - boxes[:, :2], 1e-6)
    logsize = np.log(lengths)
    modified = np.arange(len(boxes)) % 2
    base, joint = _logit(values[:, 8:10]).repeat(2, axis=0).T
    iou = _iou(values[:, :4], values[:, 4:8]).repeat(2)
    overlap = _iou(values[:, None, :4], values[None, :, :4])
    np.fill_diagonal(overlap, 0.0)
    strongest = np.maximum(base, joint)
    return np.column_stack(
        (
            base,
            joint,
            joint - base,
            modified,
            modified * (joint - base),
            values[:, 10].repeat(2),
            logsize[:, 0],
            logsize[:, 1],
            np.abs(logsize[:, 0] - logsize[:, 1]),
            iou,
            modified * (1 - iou),
            overlap.max(axis=1).repeat(2),
            base - base.max(),
            joint - joint.max(),
            base - np.median(base),
            joint - np.median(joint),
            np.full_like(base, np.median(base)),
            np.full_like(joint, np.median(joint)),
            np.full_like(base, (strongest > 0.0).mean()),
        )
    )


def _context(current, history, now):
    n = len(current) * 2
    history = list(history)
    if not history:
        return np.zeros((n, HISTORY))
    # One vote per past exposure, even if several proposals overlap.
    boxes = current[:, :8].reshape(-1, 4)
    earlier = np.concatenate([v for _, v in history])
    indices = np.cumsum([0] + [len(v) for _, v in history[:-1]])
    iou = np.maximum(_iou(boxes[:, None], earlier[None, :, :4]), _iou(boxes[:, None], earlier[None, :, 4:8]))
    source, joint = _logit(earlier[:, 8:10]).T
    old = np.maximum(source, joint)
    matched = np.maximum.reduceat(np.where(iou >= 0.2, old, -12.0), indices, axis=1)
    seen = matched > -12.0
    recent = seen[:, -1]
    repeated = seen.mean(axis=1)
    peak = matched.max(axis=1)
    active = peak > -12.0
    strength = _logit(current[:, 8:10]).max(axis=1).repeat(2)
    level = np.maximum.reduceat(old, indices)

    def area(b):
        return (b[..., 2] - b[..., 0]) * (b[..., 3] - b[..., 1])

    # A tie must not favor whichever detector happened to be listed first.
    ties = iou == iou.max(axis=1, keepdims=True)
    reference = (ties @ area(earlier[:, :4])) / ties.sum(axis=1)
    growth = np.log(np.maximum(1e-8, area(boxes)) / np.maximum(1e-8, reference)).clip(-3, 3)
    exposure = np.full(n, len(history) / 8.0)
    return np.column_stack(
        (
            exposure,
            np.full(n, (now - history[-1][0]) / 150.0),
            active,
            recent,
            repeated,
            (matched > 0).mean(axis=1),
            iou.max(axis=1),
            np.where(active, growth, 0.0),
            np.where(active, strength - peak, 0.0),
            np.where(recent, strength - matched[:, -1], 0.0),
            np.full(n, np.median(level)),
            strength - np.median(level),
            np.full(n, (level > 0).mean()),
            np.where(active, np.maximum(0, peak - strength), 0.0),
        )
    )


class SceneHistory:
    """Per camera and uninterrupted clock. Missing observations reset the context."""

    def __init__(self):
        self._past = deque(maxlen=8)
        self._group = None
        self._stamp = None

    def step(self, group, stamp, picks):
        if (
            not isinstance(group, str)
            or not group.strip()
            or type(stamp) is not int
            or (group == self._group and stamp <= self._stamp)
        ):
            raise ValueError("Expected an increasing camera clock")
        data = _read(picks)
        if not len(data) or group != self._group or stamp - self._stamp > 150:
            self._past.clear()
        self._group, self._stamp = group, stamp
        while self._past and stamp - self._past[0][0] > 420:
            self._past.popleft()
        if not len(data):
            return np.empty((0, SPATIAL + HISTORY))
        features = np.hstack((_spatial(data), _context(data, self._past, stamp)))
        self._past.append((stamp, data))
        return features


def fit(inputs, targets, weights, width):
    """Regularized logistic ranking. Fixed loss and regularizer for both feature sets."""
    from scipy.optimize import minimize

    x = inputs[:, :width]
    y = np.asarray(targets, dtype=float)
    w = np.asarray(weights, dtype=float)
    if (
        width not in (SPATIAL, SPATIAL + HISTORY)
        or x.shape != (len(y), width)
        or y.ndim != 1
        or w.shape != y.shape
        or not np.isfinite(x).all()
        or not np.isfinite(w).all()
        or not (w > 0).all()
        or set(y) != {0.0, 1.0}
    ):
        raise ValueError("Bad learning input")
    mean = x.mean(axis=0)
    scale = x.std(axis=0).clip(0.1)
    z = np.column_stack((np.ones(len(x)), ((x - mean) / scale).clip(-5, 5)))
    w = w / w.sum()

    def loss(theta):
        logits = z @ theta
        p = 1 / (1 + np.exp(-logits.clip(-50, 50)))
        penalty = 0.006 * theta
        penalty[0] = 0.0
        return (
            np.dot(w, np.logaddexp(0, logits) - y * logits) + 0.5 * theta @ penalty,
            z.T @ (w * (p - y)) + penalty,
        )

    result = minimize(
        loss,
        np.zeros(z.shape[1]),
        jac=True,
        method="L-BFGS-B",
        options={"maxiter": 300, "ftol": 1e-12, "gtol": 1e-7},
    )
    if not result.success or not np.isfinite(result.x).all():
        raise ValueError("Ranker failed to converge")
    return dict(mean=mean.tolist(), scale=scale.tolist(), weights=result.x.tolist())


def logits(model, x):
    width = len(model["mean"])
    z = ((x[:, :width] - model["mean"]) / model["scale"]).clip(-5, 5)
    w = np.asarray(model["weights"])
    return z @ w[1:] + w[0]

"""Causal, additive second-view recommendation. Never identifies smoke or vetoes alarms."""

import math

import cv2
import numpy as np

W, H = 480, 320


def previous(history, current):
    """Use completed earlier minutes of one camera, with small clock jitter."""
    now = current["stamp"]
    candidates = [
        row
        for row in history
        if row["group"] == current["group"]
        and row["size"] == current["size"]
        and row["digest"] != current["digest"]
        and 0 < now - row["stamp"] <= 390
    ]
    refs = []
    for ideal, low, high in [(60, 42, 130), (240, 180, 390)]:
        valid = [x for x in candidates if low <= now - x["stamp"] <= high]
        if not valid:
            return []
        refs.append(min(valid, key=lambda r: (abs(now - r["stamp"] - ideal), -r["stamp"])))
    if refs[0]["digest"] == refs[1]["digest"]:
        return []
    return refs


def points(img):
    found = []
    for y in (28, 160):
        for x in range(24, 456, 72):
            roi = img[y : y + 132, x : x + 72]
            p = cv2.goodFeaturesToTrack(roi, 24, 0.035, 5, blockSize=5)
            if p is None:
                continue
            level = cv2.cornerMinEigenVal(roi, 5)
            for a, b in p[:, 0].astype(int):
                if level[b, a] > 0.00012:
                    found.append([a + x, b + y])
    return np.array(found, dtype=np.float32).reshape(-1, 2)


def motion(now, old, xy):
    params = dict(
        winSize=(19, 19), maxLevel=2, criteria=(cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 12, 0.03)
    )
    a, sa, ea = cv2.calcOpticalFlowPyrLK(now, old, xy, None, **params)
    b, sb, eb = cv2.calcOpticalFlowPyrLK(old, now, a, None, **params)
    accepted = (sa[:, 0] > 0) & (sb[:, 0] > 0) & (ea[:, 0] < 18) & (eb[:, 0] < 18)
    accepted &= np.linalg.norm(b - xy, axis=1) < 1.25
    accepted &= (a[:, 0] >= 12) & (a[:, 0] < W - 12) & (a[:, 1] >= 15) & (a[:, 1] < H - 15)
    displacement = a - xy
    feet = xy[:, 1] >= 0.48 * H
    fixed = accepted & feet & (np.linalg.norm(displacement, axis=1) < 4)
    delta = np.median(displacement[fixed], axis=0) if fixed.sum() >= 5 else np.zeros(2)
    residual = displacement - delta
    lengths = np.linalg.norm(residual, axis=1)
    stationary = accepted & (lengths <= 1.7)
    moved = accepted & (lengths >= 4)
    return stationary, moved, residual, delta


def changed_field(now, old, delta):
    dx, dy = delta
    warped = cv2.warpAffine(old, np.array([[1, 0, -dx], [0, 1, -dy]], np.float32), (W, H))
    # Interior 8 x 12 grid excludes timestamps, image corners and logos.
    diff = (cv2.GaussianBlur(now, (7, 7), 0).astype(np.float32) - cv2.GaussianBlur(warped, (7, 7), 0))[
        32:288, 48:432
    ]
    diff -= np.median(diff[128:])
    active = (np.abs(diff) > 20).reshape(8, 32, 12, 32).mean(axis=(1, 3)) >= 0.35
    return int(active.sum()), int((active.sum(axis=0) >= 2).sum())


def measure(frame, refs):
    if len(refs) != 2:
        return dict(state="history")
    if any(a.shape != (H, W) or a.dtype != np.uint8 for a in [frame, *refs]):
        raise ValueError("Unexpected grayscale raster")
    xy = points(frame)
    if len(xy) < 8:
        return dict(state="texture", corners=len(xy))
    short, long = [motion(frame, old, xy) for old in refs]
    still = xy[short[0] & long[0]]
    land = still[still[:, 1] >= H * 0.48]
    columns = len(set(np.floor(land[:, 0] / 80).astype(int)))
    upper = short[1] & (xy[:, 1] < H * 0.62)
    vectors = short[2][upper]
    coherence = (
        float(np.linalg.norm((vectors / np.linalg.norm(vectors, axis=1)[:, None]).mean(axis=0)))
        if len(vectors)
        else 0.0
    )
    changed, spread = changed_field(frame, refs[1], long[3])
    return dict(
        state="measured",
        corners=len(xy),
        ground=len(land),
        sectors=columns,
        drift=len(vectors),
        drift_sectors=len(set(np.floor(xy[upper, 0] / 80).astype(int))),
        coherence=round(coherence, 4),
        cells=changed,
        columns=spread,
        anchors=still.astype(int).tolist(),
        moving=xy[upper].astype(int).tolist(),
    )


def advice(features, box):
    """A second view complements every original operational action."""
    x, y, u, v = box
    if not (0 <= x < u <= 1 and 0 <= y < v <= 1 and all(math.isfinite(n) for n in box)):
        raise ValueError("Invalid candidate")
    if features["state"] != "measured":
        return dict(second=True, reasons=[features["state"]], support=None)

    # A stationary edge beneath the lower box edge is only a proxy for a visible landmark.
    def near(a, b):
        return x - 0.05 <= a / W <= u + 0.05 and v - 0.035 <= b / H <= v + 0.12

    support = sum(near(a, b) for a, b in features["anchors"])
    grounded = features["ground"] >= 8 and features["sectors"] >= 3
    broad = features["cells"] >= 24 and features["columns"] >= 5
    drift = features["drift"] >= 5 and features["drift_sectors"] >= 2 and features["coherence"] >= 0.55
    local = sum(
        x - 0.03 <= a / W <= u + 0.03 and y - 0.03 <= b / H <= v + 0.03 for a, b in features["moving"]
    )
    reasons = []
    if not grounded:
        reasons.append("ground")
    if broad:
        reasons.append("broad")
    if drift:
        reasons.append("drift")
    if support < 3 and local >= 2:
        reasons.append("moving_base")
    return dict(second=bool(reasons), reasons=reasons, support=support)

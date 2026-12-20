"""Region-conditioned smoke review scores. No authority to raise or dismiss an alarm."""

from collections import Counter
from math import isfinite, log
import numpy as np

from scripts import fire_restart_consensus as pair
from scripts.fire_blind_infer import check

FLOOR = 0.02
SUPPORT = 0.20
MIN_BACKGROUNDS = 10
MIN_SITES = 3
REGULARIZATION = 0.05
METHODS = ("ordered", "local", "calibrated", "ranked")


def proposals(raccoon, quokka):
    """Keep all cross-detector pairs, including low scoring calibration examples."""
    pair.valid(raccoon)
    pair.valid(quokka)
    out = []
    for p, a in raccoon:
        for q, b in quokka:
            if (min(p, q) < FLOOR or max(pair.area(a), pair.area(b)) >= pair.AREA
                    or pair.iou(a, b) < pair.OVERLAP):
                continue
            out.append(dict(p=p, q=q, overlap=pair.iou(a, b),
                            box=[(x*p + y*q)/(p+q) for x, y in zip(a, b, strict=True)]))
    return sorted(out, key=lambda r: -min(r["p"], r["q"]))


def decode(features, anchor):
    """Use the trained head's regression and clipping on every cell, in row-major order."""
    y = np.asarray(features, dtype=np.float64)
    check(y.ndim == 3 and y.shape[0] == 5 and min(y.shape) > 0)
    check(np.isfinite(y).all() and np.abs(y[1:3]).max() <= .450001)
    check(isfinite(anchor) and anchor > 0)
    _, height, width = y.shape
    position = np.arange(height * width)
    z = y.reshape(5, -1).T
    sizes = anchor * np.exp(np.clip(z[:, 3:], -3, 4))
    centers = np.column_stack((position % width, position // width)) + .5 + sizes * z[:, 1:3]
    lo = np.maximum((centers - .5*sizes) / [width, height], 0.)
    hi = np.minimum((centers + .5*sizes) / [width, height], 1.)
    check((hi > lo).all())
    return z[:, 0], lo, hi


def attach(candidates, features, anchor):
    scores, lo, hi = decode(features, anchor)
    top = int(scores.argmax())
    pixels = (hi - lo).prod(axis=1)
    records = []
    for proposal in candidates:
        b = proposal["box"]
        area = np.maximum(0., np.minimum(hi, b[2:]) - np.maximum(lo, b[:2])).prod(axis=1)
        intersection = area / (pixels + pair.area(b) - area)
        matched = np.flatnonzero(intersection >= SUPPORT)
        if not len(matched):
            continue
        best = int(matched[scores[matched].argmax()])
        records.append(dict(proposal, local=float(scores[best]), cell=best,
                            global_match=bool(intersection[top] >= SUPPORT)))
    return dict(top=float(scores[top]), box=[*lo[top].tolist(), *hi[top].tolist()], records=records)


def vector(r):
    def logit(p):
        check(isfinite(p) and FLOOR <= p <= 1.)
        return log(p / max(.0001, 1.-p))
    check(isfinite(r["local"]) and pair.OVERLAP <= r["overlap"] <= 1.000001)
    return [logit(r["p"]), logit(r["q"]), r["overlap"], r["local"]]


def fit(train, samples):
    """One vote per camera/day, split across the frames and their eligible pairs."""
    check(samples.keys() == {r["digest"] for r in train} and len(train) == len(samples))
    usable = [row for row in train if samples[row["digest"]]]
    counts = Counter((r["site"], r["event"]) for r in usable)
    x, y, w = [], [], []
    for r in usable:
        items = samples[r["digest"]]
        unit = 1. / (counts[r["site"], r["event"]] * len(items))
        for item in items:
            x.append(vector(item))
            y.append(int(bool(r["box"]) and pair.iou(r["box"], item["box"]) >= .5))
            w.append(unit)
    check(set(y) == {0, 1})
    positives = sum(y)
    x, y, w = map(np.asarray, (x, y, w))
    w = w / w.sum()
    origin = w @ x
    scale = np.maximum(np.sqrt(w @ ((x - origin)**2)), 1.e-6)
    inputs = np.column_stack([np.ones(len(y)), (x-origin)/scale])
    params = np.zeros(inputs.shape[1])
    penalty = np.diag([0.] + [REGULARIZATION]*x.shape[1])
    for _ in range(30):
        pred = 1. / (1. + np.exp(-np.clip(inputs @ params, -30, 30)))
        grad = inputs.T @ (w * (pred-y)) + penalty @ params
        if np.max(np.abs(grad)) < 1.e-10:
            break
        hessian = (inputs.T * (w * pred * (1-pred))) @ inputs + penalty
        params -= np.linalg.solve(hessian, grad)
    else:
        raise ValueError("Review scoring did not converge")
    slopes = params[1:] / scale
    return dict(bias=float(params[0]-origin @ slopes), coef=slopes.tolist(),
                frames=len(usable), groups=len(counts), regions=len(x), accurate=positives)


def rank(r, model):
    value = model["bias"] + sum(v * k for v, k in zip(vector(r), model["coef"], strict=True))
    check(isfinite(value))
    return value


def calibrate(valid, samples, model, current):
    """Use negative frames only. One maximum per frame, including weaker pairs."""
    check(isfinite(current) and len(valid) == len(samples)
          and samples.keys() == {v["digest"] for v in valid})
    negatives = [r for r in valid if not r["box"]]
    support = [r for r in negatives if samples[r["digest"]]]
    sites = {r["site"] for r in support}
    enough = len(support) >= MIN_BACKGROUNDS and len(sites) >= MIN_SITES
    scores = [samples[r["digest"]] for r in support]
    return dict(fixed=current, enabled=enough, negatives=len(negatives), matched=len(support),
                sites=len(sites),
                regional=max(max(a["local"] for a in rows) for rows in scores) if enough else None,
                learned=max(max(rank(a, model) for a in rows) for rows in scores) if enough else None)


def decisions(records, cuts, model):
    """Check support *before* ranking. Return at most one supplemental box per method."""
    for r in records:
        vector(r)
        pair.valid([[1, r["box"]]])
    strong = sorted((r for r in records if min(r["p"], r["q"]) >= pair.WEAK),
                    key=lambda r: -min(r["p"], r["q"]))

    def pick(threshold, whole=False):
        return next((r["box"] for r in strong if (not whole or r["global_match"])
                     and r["local"] > threshold), None)

    fixed = pick(cuts["fixed"])
    out = dict(ordered=pick(cuts["fixed"], True), local=fixed, calibrated=fixed, ranked=fixed)
    if cuts["enabled"]:
        out["calibrated"] = pick(cuts["regional"])
        best = max(records, key=lambda a: rank(a, model), default=None)
        out["ranked"] = best["box"] if best and rank(best, model) > cuts["learned"] else None
    return out

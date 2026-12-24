"""Offline view consensus and cross-fitted smoke localization. No alarm decisions."""
from collections import Counter
from dataclasses import dataclass
from math import log, sqrt

import numpy as np

from generic_agents.smoke_regions import local
from generic_agents.smoke_sequence import _box, _unit
from scripts.fire_onset import require
from scripts.fire_onset_rank import iou


@dataclass(frozen=True)
class Region:
    box: tuple
    strength: float
    features: tuple


def shape(box):
    x, y, r, b = box
    return (x+r)/2, (y+b)/2, r-x, b-y


def delta(source, target):
    x, y, w, h = shape(source)
    a, b, c, d = shape(target)
    return (a-x)/w, (b-y)/h, log(c/w), log(d/h)


def refine(box, adjustment):
    """Bound changes in both center and scale, never invent a distant location."""
    x, y, w, h = shape(box)
    require(np.shape(adjustment) == (4,) and np.isfinite(adjustment).all(), 'Invalid adjustment')
    dx, dy, dw, dh = np.clip(adjustment, [-.2,-.2,-.4,-.4], [.2,.2,.4,.4])
    x, y = x+dx*w, y+dy*h
    w, h = w*np.exp(dw), h*np.exp(dh)
    new = tuple(float(np.clip(v, 0., 1.)) for v in (x-w/2, y-h/2, x+w/2, y+h/2))
    return new if _box(new) and local(new) and iou(box, new) >= .5 else box


def candidates(views):
    """At most one contribution per detector per anchor, irrespective of tile overlap."""
    require(len(views) == 5 and all(len(v) == 3 for v in views), 'Incomplete views')
    heads = []
    for tile, outputs in enumerate(views):
        for head, (score, box) in enumerate(outputs):
            require(_unit(score) and (box is None or _box(box)), 'Invalid model output')
            if box and score >= .05 and local(box):
                heads.append((score, tuple(box), head, tile))
    # The raw scores of the three models are not calibrated probabilities.
    regions = []
    for peak, anchor, model, tile in heads:
        if peak < .2:
            continue
        by_model = {}
        for s, b, m, t in heads:
            overlap = iou(anchor, b)
            if overlap >= .25:
                value = (sqrt(s)*overlap, s, b, t)
                if m not in by_model or value > by_model[m]:
                    by_model[m] = value
        if len(by_model) < 2:
            continue
        by_model[model] = (sqrt(peak), peak, anchor, tile)
        votes = list(by_model.values())
        weights = [v[0] for v in votes]
        box = tuple(float(x) for x in np.average([v[2] for v in votes], axis=0, weights=weights))
        if not local(box):
            continue
        support = sorted((s for _, s, _, _ in votes), reverse=True)
        strength = sqrt(support[0]*support[1])
        _, _, w, h = shape(box)
        raw = np.array([delta(box, v[2]) for v in votes])
        low = [min(1., abs(log(x/.025))/4) for x in (w, h)]
        features = (strength, support[0], support[1], float(len(votes)==3),
                    float(any(v[3]==0 for v in votes)), float(any(v[3]!=0 for v in votes)),
                    *[by_model[k][1] if k in by_model else 0. for k in range(3)],
                    min(iou(box, v[2]) for v in votes), log(w), log(h), log(w/h), *low,
                    *np.ptp(raw, axis=0), *delta(box, anchor), float(tile == 0),
                    *[float(model == m) for m in (0, 1)])
        regions.append(Region(box, strength, tuple(map(float, features))))
    return sorted(regions, key=lambda r: -r.strength)


def training_rows(groups, regions, truth):
    rows = []
    for key in groups:
        require(truth[key] and all(_box(b) for b in truth[key]), 'Missing training label')
        for region in regions[key]:
            best = max(truth[key], key=lambda b: iou(b, region.box))
            overlap = iou(best, region.box)
            rows.append((key, region.features, overlap, delta(region.box, best)))
    return rows


def regression(x, y, weights):
    """Small deterministic weighted ridge. Standardization uses training data only."""
    mean = np.average(x, axis=0, weights=weights)
    scale = np.maximum(np.average((x-mean)**2, axis=0, weights=weights)**.5, .05)
    design = np.column_stack((np.ones(len(x)), (x-mean)/scale))
    lhs = design.T * (weights / weights.sum())
    penalty = np.diag([0.] + [.1]*x.shape[1])
    beta = np.linalg.solve(lhs @ design + penalty, lhs @ y)
    require(np.isfinite(beta).all(), 'Unusable fit')
    return dict(mean=mean.tolist(), scale=scale.tolist(), beta=beta.tolist())


def fit(rows):
    """No photograph can dominate the loss by generating many overlapping candidates."""
    require(len(rows) > 0, 'No training candidates')
    keys, features, quality, offsets = zip(*rows)
    counts = Counter(keys)
    weight = np.asarray([1./counts[k] for k in keys])
    x, q, y = map(np.asarray, (features, quality, offsets))
    mask = q >= .15
    require(mask.any(), 'No localized training candidates')
    return dict(quality=regression(x, q, weight),
                adjustment=regression(x[mask], np.clip(y[mask], -.7, .7), weight[mask]))


def predict(fit, features):
    design = (np.asarray(features)-fit['mean'])/fit['scale']
    return np.r_[1., design] @ np.asarray(fit['beta'])


def choose(regions, model, prior=None):
    """Compare the same candidates. Prior agreement breaks close ties only."""
    result = dict(consensus=None, ranked=None, refined=None, recent=None)
    if not regions:
        return result
    result['consensus'] = regions[0].box
    pool = []
    for region in regions:
        score = float(predict(model['quality'], region.features))
        if score < .4:
            continue
        box = refine(region.box, predict(model['adjustment'], region.features))
        pool.append((score, region.box, box))
    if pool:
        _, result['ranked'], result['refined'] = max(pool, key=lambda p: p[0])
        result['recent'] = max(pool, key=lambda p: p[0] + .06*iou(p[2], prior))[2]
    return result


def dates(frame):
    # A local archive day can straddle midnight UTC. Exclude either common date.
    day = frame['group'].split('_', 1)[0]
    if not (len(day) == 8 and day.isdigit()):
        day = frame['group'].rsplit('_', 1)[-1].replace('-', '')
    require(len(day) == 8 and day.isdigit(), 'Missing recorded date')
    return day, frame['stamp']//86400


def partitions(frames):
    groups = {}
    for key, meta in frames.items():
        groups.setdefault(meta['group'], []).append(key)
    for keys in groups.values():
        sites = {frames[k]['site'] for k in keys}
        require(len(sites) == 1 and all(sites), 'Mixed camera group')
        days, utc = map(set, zip(*(dates(frames[k]) for k in keys)))
        fit_keys = []
        for key, frame in frames.items():
            day, stamp = dates(frame)
            if frame['site'] not in sites and day not in days and stamp not in utc:
                fit_keys.append(key)
        require(fit_keys and not set(fit_keys).intersection(keys), 'Contaminated fold')
        yield keys, fit_keys

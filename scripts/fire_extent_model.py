"""Learn a centered extent from independent archive days. No new events or live alarms."""
from collections import Counter
from itertools import product
from math import log

import numpy as np

from generic_agents.smoke_regions import local
from generic_agents.smoke_sequence import _box, _unit
from scripts.fire_continuity_model import shape
from scripts.fire_multibox_regions import candidates, iou, pick, proposals, separated
from scripts.fire_onset import require

# Both dimensions can change. The first action always leaves the prediction alone.
STEPS = (0, -1, 1, -2, 2, -3, 3, -4, 4, 5, 6)
GRID = tuple(product(STEPS, repeat=2))


def sizes(box):
    x, y, w, h = shape(box)
    for i, j in GRID:
        if not i and not j:
            yield tuple(box)
            continue
        a, b = w*2**(i/4-1), h*2**(j/4-1)
        bound = x-a, y-b, x+a, y+b
        yield bound if _box(bound) and local(bound) else None


def ceiling(box, target):
    """Post-hoc only. Max IoU for a fixed center, and separately for a fixed width and height."""
    x, y, w, h = shape(box)
    left, top, right, bottom = target
    joint = min(w, right-left)*min(h, bottom-top)
    translation = joint/(w*h+(right-left)*(bottom-top)-joint)
    def radii(c, lo, hi):
        edge = min(c, 1-c)
        return {r for r in (abs(c-lo), abs(c-hi), edge) if 0 < r <= edge}
    # For fixed other dimension each interval between edges is linear-fractional.
    maximum = max(iou((x-a,y-b,x+a,y+b), target)
                  for a in radii(x, left, right) for b in radii(y, top, bottom))
    return maximum, translation


def peaks(views):
    return list(proposals(views, top=True))


def features(p, all_peaks):
    _, _, w, h = shape(p.box)
    others = [q for q in all_peaks if q.model != p.model and iou(p.box, q.box) >= .25]
    same = [q for q in all_peaks if q.model == p.model and bool(q.tile) != bool(p.tile)
            and iou(p.box, q.box) >= .25]
    def support(choices):
        if not choices:
            return (0., 0., 0.)
        q = max(choices, key=lambda v:iou(p.box,v.box)*v.score)
        _, _, a, b = shape(q.box)
        return (1., log(a/w), log(b/h))
    return [log(w)/.55, log(h)/.55, log(w/h)/.6, p.score/.35,
            float(bool(p.tile)), *support(others), *support(same)]


def fit(rows, predictions):
    """Estimate localization utility directly, using only the open train split."""
    records = []
    for row in rows:
        require(row["split"] == "train", "Training split only")
        if not row["target"] or not row["box"]:
            continue
        truth = row["box"]
        require(_box(truth), "Invalid target")
        all_peaks = peaks(predictions[row["digest"]])
        for p in all_peaks:
            if not local(p.box) or iou(p.box, truth) <= 0:
                continue
            overlaps = [iou(b, truth) if b else 0. for b in sizes(p.box)]
            # Optimize the operational overlap threshold with a secondary continuous term.
            gains = [.8*float(v >= .5)+.2*v for v in overlaps]
            records.append(dict(day=row["event"], key=row["digest"], model=p.model,
                                features=features(p, all_peaks), utility=gains))
    require({r["model"] for r in records} == {0,1,2}, "Missing fitting head")
    return records


class Estimator:
    """One vote per training day, with a cap on the influence of repeated views."""
    def __init__(self, records):
        self.models = {}
        for model in range(3):
            group = [r for r in records if r["model"] == model]
            counts = Counter((r["day"], r["key"]) for r in group)
            days = Counter(day for day,_ in counts)
            ids = {day:i for i,day in enumerate(days)}
            x = np.asarray([r["features"] for r in group], dtype=float)
            utility = np.asarray([r["utility"] for r in group], dtype=float)
            require(x.shape == (len(group),11) and utility.shape == (len(group),len(GRID))
                    and np.isfinite(x).all() and np.isfinite(utility).all()
                    and (0 <= utility).all() and (utility <= 1).all(), "Invalid calibration")
            weights = np.asarray([1/(counts[r["day"],r["key"]]*days[r["day"]]) for r in group])
            self.models[model] = x, utility, np.asarray([ids[r["day"]] for r in group]), weights

    def estimate(self, p, all_peaks):
        x, utility, days, base = self.models[p.model]
        distance = np.square(x - features(p, all_peaks)).sum(axis=1)
        weight = np.exp(-.5*distance)*base
        mass = np.bincount(days, weights=weight)
        # Return the original in sparse neighbourhoods, including unseen extreme scales.
        if distance.min() > 9 or weight.sum()**2 < 5*float(mass@mass) or not weight.sum():
            return p.box
        values = (weight @ utility)/weight.sum()
        benefit = values-values[0]
        benefit -= np.asarray([.0125*(abs(i)+abs(j)) for i,j in GRID])
        options = list(sizes(p.box))
        index = max((i for i,b in enumerate(options) if b), key=benefit.__getitem__)
        return options[index] if benefit[index] >= .05 else p.box


def scale_pair(items, size, fixed):
    """Single-detector review control. Two scales of one model never count as two models."""
    pairs = [(a,b) for a in items if not a.tile and local(a.box) and a.score >= .1
             for b in items if b.tile and b.model == a.model and b.score >= .2 and local(b.box)
             and iou(a.box, b.box) >= .25]
    pairs.sort(key=lambda pair: -pair[0].score*pair[1].score)
    return pick(fixed, pairs, size, near=True, maximum=1)


def calibrated(fixed, extras, model, items, size):
    require(all(_box(r["box"]) and _unit(r["score"]) for r in fixed), "Invalid primary")
    refs = {(p.tile,p.model,p.rank):p for p in items}
    result = list(fixed)
    for i, item in enumerate(extras):
        leader = refs[item["witnesses"][0]]
        require(tuple(item["box"]) == leader.box and item["score"] == leader.score, "Detached leader")
        suggestion = model.estimate(leader, items)
        require(_box(suggestion) and local(suggestion), "Invalid adjustment")
        # Do not let a size change cover another currently displayed position.
        reserved = result + extras[i+1:]
        if not all(separated(suggestion, v["box"], size, True) for v in reserved):
            suggestion = leader.box
        result.append(dict(item, box=suggestion))
    return result


def decide(fixed, views, size, model):
    items = peaks(views)
    arms = {"primary":list(fixed)}
    for tag, strict in (("strong", True), ("near", False)):
        extra = pick(fixed, candidates(items, strong=strict), size, near=True)
        arms[tag] = fixed + extra
        arms[tag+"_size"] = calibrated(fixed, extra, model, items, size)
    # Only fill a previously empty review slot. Preserve every original strong position.
    addition = ([] if arms["strong"] else scale_pair(items, size, fixed))
    arms["supplement"] = arms["strong"] + addition
    arms["supplement_size"] = arms["strong_size"] + calibrated([], addition, model, items, size)
    return arms

"""Score sealed, full-frame predictions against the fixed historical smoke and camera-day sets."""
from bisect import bisect_left
from collections import Counter, defaultdict
from numbers import Real
from pathlib import Path
import re

from scripts.fire_auxiliary_score import join
from scripts.fire_crop_localization import episodes
from scripts.fire_motion_report import SILENT
from scripts.fire_onset import read, require
from scripts.fire_onset_rank import iou


def _methods(rows, predictions):
    keys = {r['key'] for r in rows}
    require(keys and len(keys) == len(rows) and all(re.fullmatch('[0-9a-f]{64}', k) for k in keys),
            'Missing or duplicate original image')
    require(isinstance(predictions, dict) and keys == predictions.keys(), 'Missing or unexpected prediction')
    require(all(isinstance(item, dict) for item in predictions.values()), 'Invalid prediction row')
    methods = next(iter(predictions.values())).keys()
    require(methods and all(isinstance(k,str) and k.strip() for k in methods), 'Missing method')
    for key, item in predictions.items():
        require(item.keys() == methods, 'Incomplete method coverage for '+key)
        for box in item.values():
            if box is None:
                continue
            require(isinstance(box,(list,tuple)) and len(box) == 4 and
                    all(isinstance(x,Real) and not isinstance(x,bool) and 0 <= x <= 1 for x in box)
                    and box[0] < box[2] and box[1] < box[3], 'Invalid normalized box for '+key)
    return sorted(methods)


def _denominators(events, controls, silent):
    marked = [r for r in events if r['truth']]
    early = [r for r in marked if 0 <= r['t'] <= 60]
    before = [r for r in early if r['t'] < 60]
    groups = {r['group'] for r in early}
    require(silent <= groups, 'Silent challenge outside the marked first minute')
    return dict(event_frames=len(events), event_groups=len({r['group'] for r in events}),
                marked_frames=len(marked), marked_groups=len({r['group'] for r in marked}),
                early_frames=len(early), early_groups=len(groups), early_dates=len({g[:8] for g in groups}),
                before_60_frames=len(before), before_60_groups=len({r['group'] for r in before}),
                prior_frames=sum(r['kind']=='pre_onset' for r in events),
                unmarked_frames=sum(r['kind'] in ('omitted','missing_annotation') for r in events),
                silent_groups=len(silent), silent_keys=sorted(silent), early_keys=sorted(groups),
                daily_frames=len(controls), per_day=dict(Counter(r['group'] for r in controls)))


def _events(rows, silent, predict):
    first, centers, prior, before = {}, {}, Counter(), set()
    correct = hints = unmarked = 0
    for row in sorted(rows, key=lambda r:r['t']):
        box = predict(row)
        if box is None:
            continue
        g,t = row['group'],row['t']
        if t < 0:
            # Even an omitted pre-zero frame breaks a claim of no prior hint.
            before.add(g)
        if row['kind']=='pre_onset':
            prior[g] += 1
        elif not row['truth']:
            unmarked += 1
        if not row['truth']:
            continue
        hints += 1
        x,y = (box[0]+box[2])/2, (box[1]+box[3])/2
        if 0 <= t <= 60 and any(l <= x <= r and top <= y <= b for l,top,r,b in row['truth']):
            centers.setdefault(g,t)
        if any(iou(box,target) >= .5 for target in row['truth']):
            correct += 1
            first.setdefault(g,t)
    early = {g:t for g,t in first.items() if 0 <= t <= 60}
    strict = sorted(g for g,t in early.items() if t < 60 and g not in before)
    return dict(hits=len(first), locations=first, hit_frames=correct, marked_hints=hints,
                early_hits=len(early), early_seconds=early, before_60=sum(t<60 for t in early.values()),
                strict=len(strict), strict_groups=strict, center_hits=len(centers), center_seconds=centers,
                prior=sum(prior.values()), prior_groups=sorted(prior), unmarked_hints=unmarked,
                silent_hits=len(silent.intersection(early)), silent_groups=sorted(silent.intersection(early)),
                silent_strict=sorted(silent.intersection(strict)))


def _day(rows):
    baseline = sorted(r['stamp'] for r in rows if r['base'])
    added = [r for r in rows if r['reported'] and not r['base']]
    distant = []
    for r in added:
        stamp = r['stamp']
        i = bisect_left(baseline,stamp-300)
        if i == len(baseline) or baseline[i] > stamp+300:
            distant.append(r)
    # A bridge can merge two original spans. Never subtract totals to count
    # independent new episodes. Also expose the load beyond a base frame's
    # five-minute neighborhood, even if intervening hints form a chain.
    union = episodes([dict(r,reported=r['base'] or r['reported']) for r in rows])
    return dict(daily_frames=len(rows), daily_hints=sum(bool(r['reported']) for r in rows),
                spans=len(episodes(rows)), new_spans=sum(not s['had_base'] for s in union),
                added_frames=len(added), added_spans=len(episodes(added)),
                distant_spans=len(episodes(distant)))


def _controls(rows, predict):
    # Each pinned group identifies one camera on one local calendar date.
    days = defaultdict(list)
    for r in rows:
        days[r['group']].append(dict(group=r['group'],stamp=r['stamp'],base=r['base'],reported=predict(r)))
    results = {day:_day(group) for day,group in days.items()}
    totals = {key:sum(x[key] for x in results.values()) for key in _day([])}
    return dict(**totals,per_day=results)


def evaluate(events, controls, silent, predictions):
    methods = _methods(events+controls, predictions)
    denominators = _denominators(events, controls, silent)
    base_hits = set()

    def evaluate_one(predict):
        amounts = _events(events, silent, predict)
        return dict(**amounts, **_controls(controls,predict),
                    silent_gain=sorted(set(amounts['silent_groups'])-base_hits))

    base = evaluate_one(lambda r:r['base'])
    base_hits.update(base['silent_groups'])
    base['silent_gain'] = []
    cue = evaluate_one(lambda r:r['base'] or r['cue'])
    candidates, combined = {}, {}
    for name in methods:
        candidates[name] = evaluate_one(lambda r:predictions[r['key']][name])
        combined[name] = evaluate_one(lambda r:r['base'] or predictions[r['key']][name])
    return dict(denominators=denominators, base=base, cue=cue, candidates=candidates, combined=combined)


def score(root, predictions):
    """Accept SHA-256 -> method -> normalized xyxy or None after freezing predictions."""
    root = Path(root)
    events, controls = join(root)
    challenge = read(root/'高敏烟雾/first-minute.json', SILENT)['groups']
    silent = {r['group'] for r in challenge if r['state']=='silent'}
    require(len(silent)==13 and {r['group'] for r in challenge} ==
            {r['group'] for r in events if r['truth'] and 0 <= r['t'] <= 60}, 'Wrong challenge group set')
    return evaluate(events, controls, silent, predictions)

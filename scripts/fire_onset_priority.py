"""Reorder one existing review box at a time. No thresholds learned from labels."""

from collections import Counter
from hashlib import sha256
from pathlib import Path
import sys

from scripts.fire_stream_gaps import PINS, iou, load, match, require, save


HEADS = ('base', 'joint', 'priority', 'strict')
FLAGS = dict(deploy=False, field_evidence=False, acceptance=False)


def select(cues, dual):
    """Use only this frame. Preserve every base review and every immediate alarm."""
    base, prior, contrast, extra, joint, _ = cues
    if base:
        require(joint == base)
        return [base]*4
    if not joint:
        return [None]*4
    require(joint == contrast)
    # Only an already-supported, small, same-position box may influence a vote.
    local = [b for b in (prior, extra) if iou(joint, b) >= .5]
    weak = [b for b, score, threshold in ((dual['box'], dual['primary'], .2),
                                          (dual['secondary_box'], dual['secondary'], .5))
            if b and score >= threshold and (b[2]-b[0])*(b[3]-b[1]) < .15 and iou(joint, b) >= .5]
    require(weak)
    votes = [joint, *weak, *local]
    # Keep one of the detector boxes. A tie preserves the original review.
    favoured = max(votes, key=lambda candidate: sum(iou(candidate, other) for other in votes))
    return [None, joint, favoured, favoured if len(votes) >= 3 else None]


def predict(folder):
    index = {name: load(folder/name/'index.json', PINS[name]) for name in ('双模型', '采样-camera')}
    for item in index.values():
        require(all(item[k] is False for k in FLAGS))

    def read(part, key, field):
        record = load(folder/part/(key+'.json'), index[part][field][key])
        require(record['plan'] == index[part]['plan'])
        return record

    results = {}
    seen = set()
    for key in sorted(index['采样-camera']['groups']):
        group = read('采样-camera', key, 'groups')
        require(group['name'] == key and group['stamps'] == sorted(set(group['stamps'])))
        run, = group['series']['full']
        require(run['visited'] == list(range(len(group['order']))) and len(group['stamps']) == len(group['order']))
        output = []
        for i, identity in enumerate(group['order']):
            pair = read('双模型', identity, 'ids')
            require(pair['key'] == identity and identity not in seen)
            seen.add(identity)
            cues = run['cues'].get(str(i), [None]*6)
            alarms = i in run['alarms']
            require(alarms == (pair['row']['primary'] >= .5) and (not alarms or cues[0]))
            chosen = select(cues, pair['row'])
            require(bool(chosen[1]) == bool(chosen[2]) and (not chosen[3] or chosen[2]))
            output.append(dict(image=identity, stamp=group['stamps'][i], alarm=alarms, boxes=chosen))
        results[key] = output
    require(len(results) == 92 and len(seen) == 584)
    return dict(**FLAGS, inputs={k:PINS[k] for k in index}, heads=list(HEADS), groups=results,
                code=sha256(Path(__file__).read_bytes()).hexdigest())


def score(rows, frames, arm):
    """Pre-mark pictures have unknown smoke state, never a negative class."""
    require([r['image'] for r in rows] == [f['sha256'] for f in frames])
    require([r['stamp'] for r in rows] == [f['stamp'] for f in frames])
    origin = next(f['stamp'] for f in frames if f['boxes'])
    pre, located, prompts = [], [], []
    for r, f in zip(rows, frames):
        t = r['stamp']-origin
        require(t < 60 and (t >= 0) == bool(f['boxes']))
        box = r['boxes'][arm]
        if not box:
            continue
        if t < 0:
            pre.append(t)
        else:
            prompts.append(t)
            if match(box, f['boxes']) >= .5:
                located.append(t)
    return dict(alarms=sum(r['alarm'] for r in rows), alerts=len(pre)+len(prompts),
                before_frames=len(pre), before_mark=int(bool(pre)), clean=int(bool(located) and not pre),
                hit=int(bool(located)), initial=int(0 in located), missed=int(not located),
                precise_frames=len(located), off_frames=len(prompts)-len(located),
                accurate_first=int(bool(located) and prompts[0] == located[0]))


def summarize(records, names, reference):
    totals = {}
    for arm in HEADS:
        totals[arm] = dict(sum((Counter(records[k][arm]) for k in names), Counter()))
        for field in records[names[0]][arm]:
            totals[arm].setdefault(field, 0)
    for arm in HEADS[:2]:
        frozen = reference['full'][arm]['total']
        require(all(frozen[key] == value for key, value in totals[arm].items() if key in frozen))
    changes = {}
    for before, after in (('base','joint'), ('base','priority'), ('base','strict'),
                          ('joint','priority'), ('joint','strict')):
        changes[before+'-'+after] = {}
        for field in ('hit','clean','accurate_first','before_mark','initial'):
            def found(arm):
                return {records[k]['number'] for k in names if records[k][arm][field]}
            old, new = found(before), found(after)
            changes[before+'-'+after][field] = dict(added=sorted(new-old), lost=sorted(old-new))
    return dict(n=len(names), totals=totals, changes=changes)


def evaluate(folder, french, output):
    path = output/'predictions.json'
    pin = save(path, predict(folder))
    # Freeze every choice before opening any annotation, including pre-mark offsets.
    groups = load(path, pin)['groups']
    refs = load(french/'labels.json', PINS['labels'])
    inventory = load(french/'inventory.json', PINS['inventory'])
    days = {row['key']:row['day'] for row in inventory['groups'] if not row['excluded']}
    require(len(groups) == len(refs) == len(days) and groups.keys() == days.keys())
    frozen = load(folder/'camera-score.json', PINS['score'])
    require(frozen['source'] == PINS['采样-camera'])
    cohort = frozen['result']['separate_groups']
    require(len(set(cohort)) == len(cohort) == 16 and set(cohort) <= groups.keys())
    ordered = sorted(refs, key=lambda x:(days[x['key']], x['frames'][0]['sha256']))
    records = {}
    for number, ref in enumerate(ordered, 1):
        key = ref['key']
        require(key not in records)
        records[key] = dict(number=number, **{arm:score(groups[key], ref['frames'], i)
                                             for i, arm in enumerate(HEADS)})
    shifts = [row for group in groups.values() for row in group if row['boxes'][1] != row['boxes'][2]]
    require(not any(row['alarm'] or row['boxes'][0] for row in shifts))
    return save(output/'comparison.json', dict(**FLAGS, predictions=pin, changed_frames=len(shifts),
        all=summarize(records, list(records), frozen['result']['all']),
        separate=summarize(records, cohort, frozen['result']['separate'])))


if __name__ == '__main__':
    print(evaluate(*map(Path, sys.argv[1:])))

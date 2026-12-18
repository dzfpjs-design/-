"""Evaluate sealed view variants retrospectively. Images are not incidents."""
import argparse
import json
from math import ceil
from pathlib import Path

from generic_agents.fire_watch_focus import review_cue
from scripts.fire_sai_results import open_predictions, truth_for
from scripts.fire_sai_score import _box, _iou, _unit
from scripts.fire_sai_source import encode, require, sha, store
from scripts.fire_sai_views import BASE, FLOOR, KEEP, VIEWS, agree, keep, plan


def verify_views(packet, policy, reference):
    require(policy == plan() and packet['pin'] == sha(policy), 'Protocol mismatch')
    rows = packet['rows']
    require(len(reference) == len(rows) == len({r['sha'] for r in rows}) > 0,
            'Incomplete or repeated photos')
    for row, base in zip(rows, reference):
        require(row['pin'] == packet['pin'] and row['sha'] == base['sha']
                and row['pixels'] == base['pixels'], 'Photo or policy mismatch')
        require(set(row['views']) == set(row['us']) == set(VIEWS), 'Missing view')
        for view, pair in row['views'].items():
            elapsed = row['us'][view]
            require(type(elapsed) is int and elapsed > 0 and len(pair) == 2, 'Missing timing or model')
            for detections in pair:
                require(len(detections) <= KEEP, 'Too many boxes')
                for score, box in detections:
                    require(_unit(score) and score >= FLOOR, 'Bad confidence')
                    _box(box)
                require(keep(detections) == detections, 'Unranked or duplicate detection')
        for name, detections in zip(('primary','secondary'),row['views']['original']):
            require(bool(detections) == (base[name] >= FLOOR), 'Unexpected primary view')
            if detections:
                q, box = detections[0]
                require(abs(base[name]-q) < 1e-6 and all(abs(x-y) < 1e-6
                        for x,y in zip(_box(base[name+'_box']),box)), 'Baseline diverged')
    return rows


def cue_for(row):
    if row['visibility'] == 'detail' and not row['alarm']:
        return review_cue(dict(threshold=.5, smoke_probability=row['primary'],
                               secondary_score=row['secondary'], box=row['primary_box'],
                               secondary_box=row['secondary_box']))


def choices(row, base):
    yield 'alarm', [base['base']] if base['alarm'] else []
    cue = cue_for(base)
    yield 'review_only', [cue] if cue else []
    for view, pair in row['views'].items():
        for model, detections in zip(('primary','secondary'), pair):
            yield view+'/'+model, [box for q,box in detections if q >= .5]
        yield view+'/paired', [box for _,box in agree(*pair)]


def update(counts, targets, proposals):
    counts['labeled' if targets else 'empty'] += 1
    if not proposals:
        return
    counts['selected_labeled' if targets else 'selected_empty'] += 1
    if targets:
        overlaps = [max(_iou(p,t) for t in targets) if p else 0 for p in proposals]
        for limit, suffix in ((.1,'10'),(.5,'50')):
            counts['first_'+suffix] += overlaps[0] >= limit
            counts['any_'+suffix] += max(overlaps) >= limit


def blank():
    return dict(labeled=0,empty=0,selected_labeled=0,selected_empty=0,
                first_10=0,first_50=0,any_10=0,any_50=0)


def summarize(rows, reference, truth):
    groups = {'all':{}, 'without_alarm':{}}
    cues = []
    for row,base in zip(rows,reference,strict=True):
        k = row['sha']
        targets = truth[k]
        buckets = ['all']
        if not base['alarm']:
            buckets.append('without_alarm')
            if targets:
                side = max(max(x2-x,y2-y) for x,y,x2,y2 in targets)
                limit = next(z for z in (.02,.05,.1,1.) if side <= z)
                buckets.append('without_alarm_side_to_'+str(limit))
        for name,boxes in choices(row,base):
            for group in buckets:
                counts = groups.setdefault(group,{}).setdefault(name,blank())
                update(counts,targets,boxes)
            if name == 'review_only' and boxes:
                overlap = max((_iou(boxes[0],t) for t in targets),default=None)
                cues.append(dict(sha=k,box=boxes[0],best_iou=overlap))
    timing = {}
    for mode in VIEWS:
        # The enhanced tiles reuse full-frame CLAHE. Report the measured incremental work.
        samples = sorted(r['us'][mode] for r in rows)
        timing[mode] = {f'p{q}':samples[ceil(q*len(samples)/100)-1] for q in (50,95)}
    return dict(groups=groups,incremental_us=timing,review_cues=cues)


def evaluate(root, out, pin):
    raw = (out/'views.json').read_bytes()
    require(sha(raw) == pin, 'Wrong prediction fingerprint')
    policy = (out/'protocol.json').read_bytes()
    batch, reference = open_predictions(root,BASE)
    rows = verify_views(json.loads(raw),policy,reference)
    truth = truth_for(root,batch)
    report = dict(views=pin,baseline=BASE,protocol=sha(policy),truth=sha(encode(truth)),
                  **summarize(rows,reference,truth))
    result = encode(report)
    store(out/'view-results.json',result)
    print('sealed',len(rows),sha(result))


if __name__ == '__main__':
    cli = argparse.ArgumentParser()
    cli.add_argument('root',type=Path)
    cli.add_argument('out',type=Path)
    cli.add_argument('pin')
    args = cli.parse_args()
    evaluate(args.root,args.out,args.pin)

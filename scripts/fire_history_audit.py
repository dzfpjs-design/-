"""Post-score review only. Never select a prediction with the help of labels."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path

from scripts.fire_history_score import (ANSWERS, FRENCH_INPUTS, TIMELINE, checked, freeze,
                                        quality, read, verified, summarize)
from scripts.fire_history_transfer import samples


def stage(outputs, features, boxes):
    """Explain where a supplementary model lost a target, independently of the baseline."""
    if not boxes:
        return 'unknown'
    if outputs['state'] != 'ready':
        return outputs['state']
    if quality(outputs['extra'], boxes) >= .5:
        return 'located'
    if quality(outputs['leader'], boxes) >= .5:
        return 'threshold'
    if any(quality(item['box'], boxes) >= .5 for item in features['choices']):
        return 'ranking'
    return 'proposal'


def partition(rows):
    positives = [r for r in rows if r['boxes']]
    missed = [r for r in positives if quality(r['p']['dual'], r['boxes']) < .5]
    before = [r for r in rows if r['background'] and r['p']['combined']]
    sessions = Counter()
    last = {}
    for r in sorted(before, key=lambda a: a['stamp']):
        # A time clump, never a count of adjudicated nuisance incidents.
        if r['group'] not in last or r['stamp']-last[r['group']] > 120:
            sessions[r['group']] += 1
        last[r['group']] = r['stamp']
    return dict(supplement=dict(Counter(r['stage'] for r in positives)),
                baseline_misses=dict(Counter(r['stage'] for r in missed)),
                early_misses=dict(Counter(r['stage'] for r in missed if r['early'])),
                prior_by_view=dict(Counter(r['group'] for r in before)),
                prior_clumps=dict(sessions))


def records(folder, source):
    out = folder/'history'
    score = read(out/'score.json')
    archive = json.loads(checked(out/'timeline.json', TIMELINE))
    foreign = samples(source, folder)
    ca = verified(folder, 'test', archive)
    fr = verified(folder, 'external', foreign)
    inputs = json.loads(checked(source/'inputs.json', FRENCH_INPUTS))
    refs = json.loads(checked(source/'annotations.json', ANSWERS))
    features = {f['key']: f for name in ('test', 'external')
                for f in read(out/(name+'.features.json'))}
    if len(features) != len(ca)+len(fr):
        raise ValueError('Overlapping samples')
    result = dict(california=[], france=[])
    origin = {}
    for r in archive:
        origin[r['event']] = min(origin.get(r['event'], float('inf')), r['stamp']-r['t'])
    for r in archive:
        boxes = [r['box']] if r['box_status']=='annotated' else []
        data = ca[r['digest']]
        feature = features[r['digest']]
        result['california'].append(dict(**r, boxes=boxes, p=data,
            background=r['box_status']=='pre_onset', early=0<=r['stamp']-origin[r['event']]<=60,
            previous=feature['previous'], stage=stage(data, feature, boxes)))
    for item, ref in zip(inputs, refs, strict=True):
        key = item['sha256']
        if ref['sha256'] != key:
            raise ValueError('Mismatched image')
        data = fr[key]
        result['france'].append(dict(event=item['source_date'], group=item['group'],
            stamp=item['timestamp'], boxes=ref['boxes'], p=data, early=False, background=False,
            source=item, reference=ref, stage=stage(data, features[key], ref['boxes'])))
    for region, subset in [('california', 'full'), ('france', 'all')]:
        if summarize(result[region]) != score[region][subset]:
            raise ValueError('Reference scores changed')
    return result


def report(data):
    summary = {region: partition(rows) for region, rows in data.items()}
    for flag in (True, False):
        items = [r for r in data['france']
                 if any(h['boxes'] for h in r['reference']['history']) == flag]
        summary['history_label_'+str(flag)] = summarize(items)
    return summary


def stratify(rows, previous):
    views = []
    lookup = {r['digest']: r for r in rows}
    origin = {}
    for r in rows:
        origin[r['event']] = min(origin.get(r['event'], float('inf')), r['stamp']-r['t'])
    for r in rows:
        views.append(dict(r, event=r['group'], early=0<=r['t']<=60,
                          before_day=r['stamp']<origin[r['event']],
                          prior_label=any(lookup[key]['boxes'] for key in r['previous'])))
    partitions = dict(views=views,
        first_minute=[r for r in views if r['early'] and r['boxes']],
        ready=[r for r in views if r['p']['state']=='ready'],
        earlier_ready=[r for r in views if r['p']['state']=='ready' and r['digest'] in previous],
        prior_to_first_view=[r for r in views if r['background'] and r['before_day']],
        other_before=[r for r in views if r['background'] and not r['before_day']],
        prior_smoke=[r for r in views if r['boxes'] and r['prior_label']],
        no_prior_label=[r for r in views if r['boxes'] and not r['prior_label']])
    return {k: summarize(v) for k,v in partitions.items()}


if __name__ == '__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('source', type=Path)
    args = parser.parse_args()
    data = records(args.folder, args.source)
    stats = report(data)
    from scripts.fire_pair_background import OUTPUT_SHA256
    previous = json.loads(checked(args.folder/'preflight.json', OUTPUT_SHA256))
    subset = stratify(data['california'], {r['current']['digest'] for r in previous})
    freeze(args.folder/'history'/'view-scores.json', subset)
    freeze(args.folder/'history'/'audit.json', stats)
    for key in ('california', 'france'):
        print(key, stats[key]['baseline_misses'])
    for key in ('history_label_True', 'history_label_False'):
        print(key, stats[key]['positive'], stats[key]['methods']['dual']['located'])

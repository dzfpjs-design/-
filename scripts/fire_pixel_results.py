"""Read the frozen view comparison. Unknown locations never count as correct."""
from collections import defaultdict
import os
from pathlib import Path
import sys

import numpy as np

from scripts import fire_pixel_views as views
from scripts.fire_auxiliary_score import join
from scripts.fire_onset import fingerprint, read, require, serialize

RESULTS = 'a403831a1c719e393bdc745e90bc75786195653c9020eac82294a7fb28a5fe2c'
METHODS = ('square', 'native', 'tiled')


def archive(root):
    folder = root/views.STUDY
    locked = read(folder/'results.json', RESULTS)
    plan = read(folder/'protocol.json', locked['plan'])
    rows = views.inputs(root)
    require(plan['sample'] == fingerprint(serialize(rows)) and
            plan['files'] == [fingerprint(Path(m.__file__).read_bytes()) for m in (views,views.engine)] and
            plan['case'] == views.CASE_PIN, 'Source or implementation changed')
    scores = {}
    for item in rows:
        key = item['digest']
        row = read(folder/'frames'/(key+'.json'), locked['files'][key])
        require(key==row['key'] and row['plan']==locked['plan'] and
                row['tiled']==views.combine(row['tiles']), 'Missing or stale predictions')
        scores[key] = row
    return scores, plan['score']


def locates(boxes, truth, threshold):
    return any(score >= threshold and views.engine.overlap(rect,target) >= .5
               for score,rect in boxes for target in truth)


def history(scores, events, controls, method, threshold):
    labelled = [r for r in events if r['key'] in scores and r['truth']]
    prior = [r for r in events if r['key'] in scores and r['kind']=='pre_onset']
    sampled = [r for r in controls if r['key'] in scores]
    require((len(labelled),len(prior),len(sampled)) == (49,52,144), 'Missing controls')
    groups = defaultdict(set)
    hits = defaultdict(int)
    for r in labelled:
        result = scores[r['key']]
        boxes = result[method]
        before = [b for view in result['tiles'] for b in view] if method=='tiled' else boxes
        for name, subset, cut in [('first',boxes[:1],threshold),('any',boxes,threshold),
                                  ('all',before,threshold),('ceiling',before,.001)]:
            if locates(subset, r['truth'], cut):
                groups[name].add(r['group'])
                hits[name] += 1
    def volume(rows):
        return sum(any(p>=threshold for p,_ in scores[r['key']][method]) for r in rows)
    return dict(groups={k:len(groups[k]) for k in ('first','any','all','ceiling')},
                hits={k:hits[k] for k in groups}, prior=volume(prior), controls=volume(sampled))


def three_sites(root, scores, method, threshold):
    folder = root/views.CASE
    plan = read(folder/'plan.json',views.CASE_PIN)
    frames = read(folder/'c3-inputs.json',plan['inputs'])
    evidence = read(folder/'c3-reading.json',plan['readings'])
    outcome = {}
    for page in evidence:
        series = sorted((f for f in frames if f['group']==page['id']), key=lambda f:f['timestamp'])
        require(len(series)==30, 'Different time series')
        seen = [i for i,f in enumerate(series,1)
                if any(p>=threshold for p,_ in scores[f['sha256']][method])]
        region = {}
        for mark in page['evidence']:
            i = mark['index']
            require(series[i-1]['sha256']==mark['sha'] and
                    series[i-1]['timestamp']==mark['stamp'],'Reading mismatches source')
            box = [v/axis for v,axis in zip(mark['bbox'],[3072,2048]*2,strict=True)]
            options = scores[mark['sha']][method]
            region[str(i)] = dict(first=locates(options[:1],[box],threshold),
                                  any=locates(options,[box],threshold),
                                  best=max((p for p,b in options if views.engine.overlap(b,box)>=.5),default=0))
        outcome[page['id']] = dict(seen=seen,region=region)
    return outcome


def run(root):
    scores, thresholds = archive(root)
    events, controls = join(root)
    records = {}
    for idx, method in enumerate(METHODS):
        ms = [v['ms'][idx] for v in scores.values()]
        print(method,'elapsed median and p95 in parallel',np.round(np.percentile(ms,[50,95])))
        for cut in thresholds:
            outcome = history(scores,events,controls,method,cut)
            sites = three_sites(root,scores,method,cut)
            print(cut,outcome, [(s,x['seen'][:1],[int(i) for i,d in x['region'].items() if d['first']])
                                 for s,x in sites.items()])
            records[f'{method}-{cut}'] = dict(results=outcome,sites=sites)
    return views.engine.clips.maps.seal(root/views.STUDY/'evaluation.json',
        dict(source=RESULTS, code=fingerprint(Path(__file__).read_bytes()), records=records))


if __name__ == '__main__':
    os.umask(0o077)
    print(run(Path(sys.argv[1]).resolve()))

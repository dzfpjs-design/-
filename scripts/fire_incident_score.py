"""Audit detections only after incident linkage. No model results enter matching."""
import argparse
from collections import defaultdict
from pathlib import Path
import os

from scripts.fire_bench import MODELS, THRESHOLD
from scripts.fire_bench_report import replay_inputs
from scripts.fire_incident_links import read, resolve
from scripts.fire_pair_data import freeze, sha, LABELS

TEMPORAL = '5411c668c5a9fdc3bd7dbbad04fabe7e8fdbdd925981631a30b23bb10a2437d1'


def first_response(frames, method, limit):
    result = []
    for frame in frames:
        if frame['truth']!=1 or not 0<=frame['t']<=limit:
            continue
        score = frame['prediction'][method]
        if score>=THRESHOLD:
            result.append(frame['t'])
    return min(result,default=None)


def cohort(views, groups):
    output = []
    for view in views:
        frames = groups[view['group']]
        if not frames or any(row['onset']!=view['onset'] for row in frames):
            raise ValueError('Missing benchmark group or wrong archive clock')
        if not any(r['truth']==1 and 0<=r['t']<=600 for r in frames):
            raise ValueError('No observations within ten minutes')
        times = {key:first_response(frames,key,600) for key in (*MODELS,'vit_top1')}
        prior = {key:any(r['prediction'][key]>=THRESHOLD for r in frames
                         if r['truth']==0 and r['t']<0) for key in times}
        output.append(dict(group=view['group'], official_candidate=view['linked'], prior=prior,
            early_frame=any(r['truth']==1 and 0<=r['t']<=60 for r in frames),
            seconds=times))
    totals = {key:[sum(1 for r in output if r['seconds'][key] is not None
                        and r['seconds'][key]<=limit) for limit in (60,600)]
              for key in (*MODELS,'vit_top1')}
    prior = {key:sum(r['prior'][key] for r in output) for key in totals}
    clear = {key:sum(not r['prior'][key] and r['seconds'][key] is not None and r['seconds'][key]<=60
                     for r in output) for key in totals}
    return dict(n=len(output),early=sum(r['early_frame'] for r in output),responses=totals,
                triggered_before=prior,first_minute_without_prior=clear,details=output)


def score(root, trial, archive, geo):
    linked = read(archive/'crosscheck.json')
    if linked['geometry']!=sha(geo.read_bytes()):
        raise ValueError('Different camera metadata')
    for name in ('views.json','wfigs.json'):
        if linked['identity'][name]!=sha((archive/name).read_bytes()):
            raise ValueError('Different archive')
    expected = resolve(read(archive/'views.json'),read(archive/'wfigs.json'),read(geo)['by_view'])
    if linked['views']!=expected:
        raise ValueError('Linkage must precede scoring')
    rows = list(replay_inputs(root/'manifest.json',trial))
    temp = trial/'temporal.json'
    excluded = root/'labels'/'anshumand-omit_mislabeled.txt'
    if sha(temp.read_bytes())!=TEMPORAL or sha(excluded.read_bytes())!=LABELS[excluded.name]:
        raise ValueError('Changed comparator or exclusion list')
    omit = set(excluded.read_text().split())
    temporal = read(temp)
    if {r['sha256'] for r in rows}!=set(temporal):
        raise ValueError('Incomplete sequence outputs')
    groups = defaultdict(list)
    for r in rows:
        if r['group']+'/'+Path(r['file']).stem in omit:
            continue
        r['prediction']['vit_top1'] = temporal[r['sha256']]
        groups[r['group']].append(r)
    all_views = [v for v in expected if v['split']=='manifest']
    matches = [v for v in all_views if v['linked']]
    lone = [v for v in matches if sum(p['candidate'] for p in v['potential'])==1]
    if len({v['linked'] for v in matches})!=len(matches):
        raise ValueError('Repeated incident')
    data = {name:cohort(views,groups) for name,views in
            [('all',all_views),('consistent',matches),('single',lone)]}
    freeze(archive/'responses-with-history.json',data)
    series = []
    for item, view in zip(data['consistent']['details'], matches, strict=True):
        hit, = [p for p in view['potential'] if p['irwin']==view['linked']]
        images = [dict(key=row['sha256'], stamp=row['timestamp'], t=row['t'],
                       name=row['file'], box=row['prediction']['review_box']
                       if row['prediction']['primary_or_review'] else None,
                       responded=bool(row['prediction']['primary_or_review']),
                       temporal=row['prediction']['vit_top1'])
                  for row in groups[view['group']] if row['t']<=600]
        if any(r['responded']!=bool(r['box']) for r in images):
            raise ValueError('No location for detector response')
        series.append(dict(date=view['fire'][:8], name=hit['name'][:36],
                           distance=hit['distance_km'], seconds=hit['seconds'],
                           others=sum(p['candidate'] for p in view['potential'])-1,
                           images=sorted(images,key=lambda r:r['stamp'])))
    freeze(archive/'review.json',series)
    for name,results in data.items():
        print(name, results['n'],results['early'],results['responses'])


if __name__=='__main__':
    os.umask(0o077)
    p = argparse.ArgumentParser(description=__doc__)
    for key in ('root','trial','archive','geo'):
        p.add_argument(key,type=Path)
    score(**vars(p.parse_args()))

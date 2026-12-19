"""Reproduce the camera experiment without joining annotations across cameras or fire IDs."""
import argparse
from collections import Counter,defaultdict
from hashlib import sha256
import json
from pathlib import Path

import numpy as np

from generic_agents.fire_watch_focus import compact
from scripts import fire_ring_replay as replay
from scripts.fire_feature_maps import checked,seal
from scripts.fire_prior_cues import require


def hit(box,target):
    if not box or not target:
        return False
    a,b,x,y = box
    u,v,w,h = target
    intersection = max(0,min(w,x)-max(a,u))*max(0,min(y,h)-max(b,v))
    total = (x-a)*(y-b)+(w-u)*(h-v)-intersection
    return total>0 and intersection/total>=.5


def extra(base,pred,limit):
    if not (pred and pred['score']>limit and base['good']):
        return None
    if base['cue'] or base['alarm'] or base['follow']:
        return None
    return compact(pred['box'])


def read(path,pin):
    return json.loads(checked(path,pin))


def measurements(entries):
    require(len({r['i'] for r in entries})==len(entries))
    def count(field):
        selected = [r for r in entries if r[field]]
        return [len(selected),len({row['group'] for row in selected})]
    return {k:count(k) for k in ('labeled','candidate','peak','existing','added','combined')}


def first_alarm(entries):
    """One clock per view. Similar names, dates and visibility do not identify a common fire."""
    by_camera = defaultdict(list)
    for row in entries:
        if row['labeled']:
            by_camera[row['group']].append(row)
    result = {}
    for group,items in by_camera.items():
        first = min(i['stamp'] for i in items)
        def time_for(key):
            times = [i['stamp']-first for i in items if i[key]]
            return min(times) if times else None
        result[group] = dict(first=first,alarm=time_for('alarm'),located=time_for('existing'),
                             combined=time_for('combined'))
    return result


def characterize(data,baseline,estimates,limit,arm,labels=None):
    background = replay.background(labels) if labels is not None else set()
    entries = []
    for i,((row,points),base,pred) in enumerate(zip(data,baseline,estimates,strict=True)):
        require(row['i']==i and row['watch']==base['watch'])
        support = replay.choose(points,arm)
        require(not pred or (len(support) and 0<=pred['score']<=1))
        supplement = extra(base,pred,limit)
        entry = dict(i=i,new=bool(supplement),weak=base['weak'],alarm=base['alarm'],
                     state=row['state'],cost=row['ms'],candidates=len(support))
        if labels is not None:
            original = labels[i]
            require(original['digest']==base['digest'])
            truth = original['box']
            entry.update(group=original['group'],t=original['t'],stamp=original['stamp'],
                         labeled=bool(truth),before=i in background)
            if truth:
                x,y,a,b = truth
                entry.update(candidate=bool(np.any((support[:,0]>=x)&(support[:,0]<=a)&
                            (support[:,1]>=y)&(support[:,1]<=b))),
                            peak=hit(pred and pred['box'],truth),existing=hit(base['cue'],truth),
                            added=hit(supplement,truth),combined=hit(base['cue'] or supplement,truth))
        entries.append(entry)
    return entries


def pressure(entries):
    return dict(n=len(entries),extra=sum(r['new'] for r in entries),
                new=sum(r['new'] and not r['weak'] for r in entries),
                weak=sum(r['new'] and r['weak'] for r in entries))


def compare(prior,output,parts,samples,pin,scores):
    baseline = read(prior/'baseline.json',replay.BASE)
    require((baseline['index'],baseline['days'])==(replay.INDEX,replay.DAYS))
    index = read(output/'scores.json',scores)
    policy = read(output/'method.json',index['method'])
    require(policy['source']==pin and policy['seed']==replay.SEED and
            policy['script']==sha256(Path(replay.__file__).read_bytes()).hexdigest())
    results = {}
    for arm in replay.ARMS:
        run = read(output/(arm+'-scores.json'),index['files'][arm])
        fixed = read(output/(arm+'-calibration.json'),run['calibration'])
        require(fixed['method']==run['method']==index['method'])
        limit,n = replay.threshold(fixed['calibration'],parts['valid'])
        require((limit,n)==(fixed['limit'],fixed['count']))
        def make(name):
            return characterize(samples[name],baseline['scores'][name],run['predictions'][name],
                                limit,arm,parts.get(name))
        series,days = make('timeline'),make('days')
        marked = [r for r in series if r['labeled']]
        clocks = first_alarm(marked)
        results[arm] = dict(limit=limit,training=fixed['training'],calibration_count=n,
            cameras=clocks,early=measurements([r for r in marked if 0<=r['t']<60]),
            inclusive=measurements([r for r in marked if 0<=r['t']<=60]),
            from_mark=measurements([r for r in marked if r['stamp']-clocks[r['group']]['first']<=60]),
            whole=measurements(marked),before=pressure([r for r in series if r['before']]),
            days=[pressure(days[:1440]),pressure(days[1440:])],
            status=Counter(r['state'] for r in series),
            mean_candidates=round(float(np.mean([r['candidates'] for r in series])),2),
            day_status=Counter(r['state'] for r in days),
            elapsed_ms=np.round(np.percentile([r['cost'] for r in days],[50,95]),1).tolist())
    print('evaluation',seal(output/'result.json',dict(results=results,source=pin,scores=scores,
          baseline=replay.BASE,unit='camera sequence',incident_metrics=None)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('step',choices=('extract','fit','compare'))
    parser.add_argument('root',type=Path)
    parser.add_argument('prior',type=Path)
    parser.add_argument('output',type=Path)
    parser.add_argument('--index')
    parser.add_argument('--scores')
    args = parser.parse_args()
    opened,parts = replay.setup(args.root,args.prior)
    if args.step=='extract':
        replay.extract(opened,args.output)
        return
    require(args.index)
    samples = replay.materialize(opened,args.output,args.index)
    if args.step=='fit':
        replay.fit(parts,samples,args.output,args.index)
    else:
        require(args.scores)
        compare(args.prior,args.output,parts,samples,args.index,args.scores)


if __name__=='__main__':
    main()

"""Offline JPEG comparison on existing development and background records only."""
from pathlib import Path
import argparse
import json
import numpy as np

from generic_agents.fire_visibility import _quality
from scripts.fire_bench import checksum
from scripts.fire_camera_interval import overlap
from scripts.fire_codec_train import earliest
from scripts.fire_feature_maps import checked,seal
from scripts.fire_prior_cues import require
from scripts.fire_ridge_proposals import datasets,source,BASE

RESULT = 'e987309848ca357cf634ec19c67d735d9b1594dcec4faddb9724436554dde771'
ARMS = ('72','92')


def hits(rows,labels):
    require(len(rows)==len(labels))
    return {i for i,(row,t) in enumerate(zip(rows,labels,strict=True))
            if t.get('box') and overlap(row['cue'],t['box'])>=.5}


def compare(records,labels,ids):
    result = {}
    sets = []
    for arm in ARMS:
        rows = [row[arm] for row in records]
        match = hits(rows,labels).intersection(ids)
        sets.append(match)
        result[arm] = dict(alarms=sum(rows[i]['alarm'] for i in ids),
                           cues=sum(bool(rows[i]['cue']) for i in ids),
                           matches=len(match),views=len({labels[i]['group'] for i in match}))
    return dict(size=len(ids),lost=sorted(sets[0]-sets[1]),gained=sorted(sets[1]-sets[0]),scores=result)


def stats(root,encoded,dest,*,index=RESULT):
    directory = dest/'compression'
    output = json.loads(checked(directory/'index.json',index))
    policy = json.loads(checked(directory/'policy.json',output['policy']))
    require(policy['source']==checksum(Path(__file__).with_name('fire_camera_jpeg.py').read_bytes()))
    require(set(output['parts'])=={'valid','timeline','days'} and policy['threshold']==.5 and
            policy['qualities']==[72,92])
    prior = json.loads(checked(encoded/'baseline.json',BASE))
    require(policy['models']==prior['models'] and policy['provider']==prior['provider'])
    all_sets = datasets(root,encoded)
    truth = source(root)
    result,all_rows,limited = {},[],[]
    for name,subset in output['parts'].items():
        folder,seq = all_sets[name]
        baseline = prior['scores'].get(name)
        scores = [None]*len(seq)
        for key,pin in subset.items():
            part = json.loads(checked(directory/name/key,pin))
            require(part['policy']==output['policy'])
            for row in part['items']:
                i,arms = row['index'],row['scores']
                require(0<=i<len(seq) and scores[i] is None and row['digest']==seq[i]['digest'])
                require(arms['72']['sha']==seq[i]['watch'] and set(arms)==set(ARMS))
                if baseline:
                    base = baseline[i]
                    require(base['digest']==row['digest'] and base['watch']==arms['72']['sha'])
                    current = arms['72']
                    require(all(base[k]==current[k] for k in ('primary','secondary','alarm','follow','weak')))
                    if base['good']!=current['good']:
                        # Historical control predates the check for features confined
                        # to the foreground. No other score changes are permitted.
                        raw = checked(folder/(row['digest']+'.watch.jpg'),seq[i]['watch'])
                        require(name=='days' and base['good'] and current['cue'] is None and
                                _quality(raw)==(False,False,True))
                        limited.append(dict(index=i,prior_cue=bool(base['cue'])))
                    else:
                        require(base['cue']==current['cue'])
                scores[i] = arms
        require(all(scores))
        all_rows.extend(scores)
        if name=='days':
            result[name] = compare(scores,seq,range(len(seq)))
            continue
        labels = truth[name]
        start = earliest(labels)
        marked = [i for i,t in enumerate(labels) if t['box'] and
                  (name!='timeline' or t['box_status']=='annotated')]
        result[name] = dict(
            early=compare(scores,labels,[i for i in marked if 0<=labels[i]['t']<60]),
            minute=compare(scores,labels,[i for i in marked if 0<=labels[i]['t']<=60]),
            marked=compare(scores,labels,marked),
            earlier=compare(scores,labels,[i for i,t in enumerate(labels)
                          if not t['box'] and t['stamp']<=start[t['event']]-300]))
    require(len(all_rows)==4205 and len(limited)==33 and sum(v['prior_cue'] for v in limited)==1)
    cost = {}
    for arm in ARMS:
        amounts = [x[arm]['bytes'] for x in all_rows]
        times = [x[arm]['elapsed_ns']/1e6 for x in all_rows]
        cost[arm] = dict(bytes=sum(amounts),mean_bytes=sum(amounts)/len(amounts),max_bytes=max(amounts),
                         median_ms=float(np.median(times)),p95_ms=float(np.percentile(times,95)))
    return seal(dest/'quality.json',dict(index=index,records=len(all_rows),results=result,cost=cost,foreground=limited))


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ('root','encoded','dest'):
        parser.add_argument(field,type=Path)
    parser.add_argument('--index',default=RESULT,help='SHA-256 from the independently sealed replay')
    args = parser.parse_args()
    print(stats(args.root.resolve(),args.encoded,args.dest,index=args.index))

"""Judge frozen same-source prompts and report ties for pairs with no signal."""
from collections import defaultdict
import argparse
import os
from pathlib import Path

from scripts.fire_pair_data import sha,freeze
from scripts.fire_vision_compare import fit
from scripts.fire_vision_predict import read
from scripts.fire_vision_priority import stats

METHODS=('raw','score','other_station')


def paired(cases):
    by_group=defaultdict(list)
    for row in cases:
        by_group[row['group']].append(row)
    results={name:dict(won=0,lost=0,tied=0) for name in METHODS}
    same=0
    for group in by_group.values():
        if len(group)!=2 or len({r['smoke'] for r in group})!=2 or len({r['view'] for r in group})!=1:
            raise ValueError('Pair must have one control and one target from the same view')
        pos,neg=sorted(group,key=lambda r:not r['smoke'])
        if pos['trigger'] and neg['trigger']:
            same+=1
        for key in METHODS:
            # Inactive images never advance to review. Two inactive images tie.
            first=pos[key] if pos['trigger'] else -1.
            second=neg[key] if neg['trigger'] else -1.
            outcome='won' if first>second else 'lost' if first<second else 'tied'
            results[key][outcome]+=1
    return dict(pairs=len(by_group),both_triggered=same,comparison=results)


def summarise(cases):
    prompts=[r for r in cases if r['trigger']]
    metrics=dict(positive=sum(r['smoke'] for r in cases),negative=sum(not r['smoke'] for r in cases),
        emitted_smoke=sum(r['smoke'] for r in prompts),located=sum(r['located'] for r in prompts),
        emitted_control=sum(not r['smoke'] for r in prompts))
    for name in METHODS:
        metrics[name]=stats(prompts,name)
    return metrics


def join(source,dest):
    pins={'inputs.json':'256fe2302ec965a096fcb59a7c68a05d5c66fa5acfcdb35c794792b60824cea0',
          'labels.json':'caa6c4bbcbf4051453f420900f3bf44d2e4d2b65f4ed5cf2cd8298ed4d1ba4ed',
          'geometry.json':'ae0840b2dc4fb562c3d6aeec3ae5580061df62fb6e0b4d11d860add1df9f9652'}
    if any(sha((source/k).read_bytes())!=v for k,v in pins.items()):
        raise ValueError('Different external archive or geometry review')
    geo=read(source/'geometry.json')['groups']
    plan=read(source/'inputs.json')
    link=read(dest/'matched.order.json')
    if (link['source']!=sha((source/'inputs.json').read_bytes())
          or link['primary']!=sha((dest/'matched.primary.json').read_bytes())
          or link['training']!=sha((dest/'existing.order.json').read_bytes())
          or link['code']!=sha(Path(__file__).with_name('fire_priority_transfer.py').read_bytes())):
        raise ValueError('Input version changed')
    labels=read(source/'labels.json')
    rows=[]
    for inp,answer,p in zip(plan,labels,link['results'],strict=True):
        if (not inp['sha256']==answer['sha256']==p['digest'] or inp['group']!=answer['group']
            or inp['split']!=answer['split'] or bool(answer['boxes'])!=bool(answer['truth'])
            or any((p[name] is not None)!=bool(p['trigger']) for name in METHODS[1:])):
            raise ValueError('Unexpected decisions or annotations')
        rows.append(dict(**p,key=p['digest'],smoke=bool(answer['truth']),split=inp['split'],
            group=inp['group'],site=inp['site'],view=(inp['site'],inp['view']),
            located=fit(p['box'],answer['boxes'])))
    stages={}
    for name in sorted({r['split'] for r in rows}):
        block=[r for r in rows if r['split']==name]
        stages[name]=summarise(block)
        if name!='pool':
            stages[name]['pairs']=paired(block)
    stages['all']=summarise(rows)
    close=[r for r in rows if r['split']!='pool' and geo[r['group']]['status']=='close']
    stages['close']=dict(**summarise(close),pairs=paired(close))
    freeze(dest/'matched.results.json',dict(labels=sha((source/'labels.json').read_bytes()),
           frozen=sha((dest/'matched.order.json').read_bytes()),metrics=stages))
    for label,s in stages.items():
        print(label,s['positive'],s['negative'],s['emitted_smoke'],s['emitted_control'],s['located'],
              [(s[k].get('auc'),s[k].get('top_half')) for k in METHODS])
    return rows


if __name__=='__main__':
    os.umask(0o077)
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('source',type=Path)
    p.add_argument('dest',type=Path)
    join(**vars(p.parse_args()))

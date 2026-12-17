"""Retrospective inset calibration on older French labels. Keep the source region and alarm unchanged."""
import argparse
from pathlib import Path
import os
import numpy as np

from scripts.fire_vision_predict import read
from scripts.fire_vision_compare import fit,center
from scripts.fire_pair_data import freeze
from scripts.fire_localization import normalize


def learn(examples):
    ratios=[]
    for row in examples:
        if len(row['gt'])!=1 or not row['vision']:
            continue
        a=np.asarray(normalize(row['vision']))
        b=np.asarray(normalize(row['gt'][0]))
        ratios.append((b[2:]-b[:2])/(a[2:]-a[:2]))
    if len(ratios)<40:
        raise ValueError('Insufficient alignment observations')
    # No selection by prediction quality. Preserve all responses, including bad locations.
    factors=np.clip(np.median(ratios,axis=0),.20,1.)
    return dict(count=len(ratios),factors=factors.tolist())


def inset(box,factors):
    if not box:
        return None
    if len(factors)!=2 or not all(.20<=f<=1. for f in factors):
        raise ValueError('Invalid inset')
    l,t,r,b=normalize(box)
    w,h=(r-l)*(1-factors[0])*.5,(b-t)*(1-factors[1])*.5
    return [l+w,t+h,r-w,b-h]


def measurements(rows):
    out={}
    for policy in ('base','vision','added','inner','supplement'):
        marks=[r for r in rows if r['truth'] and r[policy]]
        found=[r for r in marks if fit(r[policy],r['truth'])]
        out[policy]=dict(response=len(marks),center=sum(center(r[policy],r['truth']) for r in marks),
              hit=len(found),false=sum(bool(not r['truth'] and r[policy]) for r in rows),
              groups=len({r['group'] for r in found if r.get('group')}))
    return out


def run(work):
    folder=work/'local'
    prior=read(folder/'review.json')
    model=learn(prior['new']+prior['external.inputs'])
    freeze(folder/'inset.json',model)
    locked=read(folder/'matched.single-audit.json')['details']
    prior_keys={r['key'] for name in prior for r in prior[name]}
    if prior_keys & {r['key'] for r in locked}:
        raise ValueError('Images repeated across time')
    california=[dict(key=r['key'],truth=r['gt'],base=r['dual'],vision=r['vision'],
                     added=r['augmented'],group=r['group'],t=r['t'])
                for r in prior['timeline'] if r['gt'] or r['pre']]
    for item in locked+california:
        item['inner']=inset(item['vision'],model['factors'])
        item['supplement']=item['base'] or item['inner']
    report=dict(all=measurements(locked),
        pairs=measurements([r for r in locked if r['split']!='pool']),
        california=measurements(california),
        early=measurements([r for r in california if 0<=r['t']<=60]))
    freeze(folder/'inset.scores.json',report)
    print(model)
    for k,v in report.items():
        print(k,*[(m['hit'],m['groups'],m['false']) for m in v.values()])


if __name__=='__main__':
    os.umask(0o077)
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('work',type=Path)
    run(**vars(p.parse_args()))

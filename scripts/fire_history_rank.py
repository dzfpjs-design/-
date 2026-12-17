"""Train a location-specific proposal scorer with frozen splits, then seal it for transfer."""
from __future__ import annotations

import argparse
from collections import Counter
import os
from pathlib import Path

import numpy as np
from scipy.optimize import minimize
from scipy.special import expit

from scripts.fire_localization import normalize, overlap
from scripts.fire_pair_data import freeze, sha, SPLITS
from scripts.fire_pair_background import INPUTS, checked
from scripts.fire_pair_eval import read, check_splits
from scripts.fire_history_views import digest, fingerprint


def code():
    return {name:digest(Path(__file__).with_name(name+'.py')) for name in
            ('fire_history_data','fire_history_views','fire_history_features','fire_history_rank',
             'fire_pair_model','fire_pair_motion')}


def reconcile(samples,features):
    """Features expose only image keys and prior acquisition times, never event labels."""
    expected={(r['group'],r['stamp']):r['digest'] for r in samples if r.get('target',True)}
    if len(features)!=len(expected):
        raise ValueError('Missing candidate frame')
    history={(r['group'],r['digest']):r['stamp'] for r in samples}
    seen=set()
    for f in features:
        row=f['group'],f['stamp']
        if row in seen or f['key']!=expected.get(row):
            raise ValueError('Prediction not tied to its original view')
        seen.add(row)
        stamp=f['stamp']
        for key in f['previous']:
            earlier=history[(f['group'],key)]
            if not 255<=stamp-earlier<=345:
                raise ValueError('Time gap or future frame')
            stamp=earlier
        if (f['state']=='ready')!=bool(f['choices']) or (f['choices'] and len(f['previous'])!=3):
            raise ValueError('History not available')
        for c in f['choices']:
            normalize(c['box'])
    return {(f['group'],f['stamp']):f for f in features}


def independent(folder):
    locked={k:read(folder/(k+'.json')) for k in SPLITS}
    for split in SPLITS:
        checked(folder/(split+'.json'),INPUTS[split])
    check_splits(locked)
    owners={}
    for split,rows in locked.items():
        for row in rows:
            for side in ('current','reference'):
                key=row[side]['digest']
                if owners.setdefault(key,split)!=split:
                    raise ValueError('Image shared by two splits')
    outputs={}
    for split in ('train','valid'):
        rows=read(folder/'history'/(split+'.json'))
        # Verify both labels and the additional negative frames against the
        # original registration of event, site and acquisition clock.
        instants={(r['group'],r['current']['stamp']):r for r in locked[split]}
        clocks={(r['group'],r['site'],r['current']['stamp']-r['t']) for r in locked[split]}
        if len({r['digest'] for r in rows})!=len(rows):
            raise ValueError('Repeated frame')
        for r in rows:
            event=r['group'],r['site'],r['stamp']-r['t']
            if r['split']!=split or event not in clocks or owners.setdefault(r['digest'],split)!=split:
                raise ValueError('Leaking historical view')
            if r['target'] and r['t']>=0:
                orig=instants[(r['group'],r['stamp'])]
                if not r['box'] or orig['box']!=r['box'] or orig['current']['digest']!=r['digest']:
                    raise ValueError('Changed target')
            if r['t']<0 and r['box']:
                raise ValueError('Positive box in negative sample')
        feats=read(folder/'history'/(split+'.features.json'))
        by_stamp=reconcile(rows,feats)
        outputs[split]=[(r,by_stamp[(r['group'],r['stamp'])]) for r in rows if r['target']]
    return outputs


def fit(training):
    """Regularized logistic ranking. Small overlaps are excluded as ambiguous."""
    feats,labels,weight=[],[],[]
    for r,f in training:
        for c in f['choices']:
            match=overlap(r['box'],c['box']) if r['box'] else 0.
            if .1<match<.35:
                continue
            feats.append(c['features'])
            labels.append(float(match>=.35))
            weight.append(1. if match<.35 else 1. if match>=.50 else .4)
    x=np.asarray(feats)
    y=np.asarray(labels)
    if y.sum()<10 or (1-y).sum()<10 or not np.isfinite(x).all():
        raise ValueError('Insufficient training examples')
    mean=x.mean(axis=0)
    std=x.std(axis=0).clip(.02)
    x=np.clip((x-mean)/std,-6,6)
    w=np.asarray(weight)
    for k in (0.,1.):
        w[y==k]/=w[y==k].sum()*2

    def objective(beta):
        score=x@beta[:-1]+beta[-1]
        err=w@(np.logaddexp(score,0.)-score*y)
        residual=w*(expit(score)-y)
        penalty=.005
        grad=x.T@residual+penalty*beta[:-1]
        return err+.5*penalty*(beta[:-1]@beta[:-1]),np.r_[grad,residual.sum()]
    opt=minimize(objective,np.zeros(x.shape[1]+1),jac=True,method='L-BFGS-B',options={'maxiter':400})
    if not opt.success or not np.isfinite(opt.x).all():
        raise ValueError('Fit did not converge')
    return dict(center=mean.tolist(),scale=std.tolist(),coefficients=opt.x.tolist(),
                candidates=len(y),positive=int(y.sum()))


def top(features,model):
    if not features['choices']:
        return dict(score=0.,box=None)
    x=np.asarray([c['features'] for c in features['choices']])
    beta=np.asarray(model['coefficients'])
    z=np.clip((x-model['center'])/model['scale'],-6,6)
    scores=expit(z@beta[:-1]+beta[-1])
    if not np.isfinite(scores).all():
        raise ValueError('Non-finite score')
    i=int(np.argmax(scores))
    return dict(score=float(scores[i]),box=features['choices'][i]['box'])


def calibrate(model,examples):
    peaks=[top(f,model)['score'] for r,f in examples if r['t']<0 and f['state']=='ready']
    if len(peaks)<10:
        raise ValueError('Too few usable background frames')
    return peaks


def train(folder):
    out=folder/'history'
    examples=independent(folder)
    model=fit(examples['train'])
    negatives=calibrate(model,examples['train'])
    valid=calibrate(model,examples['valid'])
    # A research review threshold, never the operator's alarm threshold.
    limit=max(.5,float(np.quantile(negatives,.995,method='higher')),max(valid))
    model.update(cutoff=limit,train_negative=len(negatives),valid_negative=len(valid),
                 sources=code(),config=read(out/'cache/model.json'),
                 inputs={name:digest(out/name) for split in ('train','valid') for name in
                         (split+'.json',split+'.features.json')})
    freeze(out/'ranker.json',model)
    print('fitted',model['candidates'],model['positive'],'threshold',round(limit,5),
          'calibration',len(negatives),len(valid))
    for k,subset in examples.items():
        located={r['event'] for r,f in subset if r['box'] and (p:=top(f,model))['score']>limit
                 and overlap(r['box'],p['box'])>=.5}
        print(k,len(located),'events with matching supplementary box')


def load(folder):
    out=folder/'history'
    model=read(out/'ranker.json')
    if model['sources']!=code() or model['config']!=read(out/'cache/model.json'):
        raise ValueError('Changed experiment')
    for name,pin in model['inputs'].items():
        checked(out/name,pin)
    return model


def predict(features,model):
    # A primary or existing review result remains outside this decision.
    outputs=[]
    for row in features:
        best=top(row,model)
        outputs.append(dict(key=row['key'],group=row['group'],stamp=row['stamp'],
                            state=row['state'],best=best['box'],score=best['score'],
                            extra=best['box'] if best['score']>model['cutoff'] else None))
    return outputs


def forecast(folder,name):
    model=load(folder)
    out=folder/'history'
    path=out/(name+'.features.json')
    features=read(path)
    decisions=predict(features,model)
    freeze(out/(name+'.forecast.json'),dict(rank=fingerprint(model),features=digest(path),
           outputs=decisions,checksum=fingerprint(decisions)))
    print(name,len(decisions),'coverage',dict(Counter(r['state'] for r in features)))


if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    parser.add_argument('mode',choices=['train','test','external'])
    args=parser.parse_args()
    if args.mode=='train':
        train(args.folder)
    else:
        forecast(args.folder,args.mode)

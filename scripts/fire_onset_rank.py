"""Fit a CPU supplement on development groups and lock the operating point before replay."""
from collections import Counter
from pathlib import Path
import argparse
import os
import numpy as np

from scripts.fire_onset import read, require, fingerprint, serialize, FILES, lock


def iou(a,b):
    if a is None or b is None:
        return 0.
    x,y,r,s=a
    l,t,u,v=b
    common=max(0,min(u,r)-max(l,x))*max(0,min(v,s)-max(t,y))
    return common/max(1e-10,(r-x)*(s-y)+(u-l)*(v-t)-common)


def data(history,work,name):
    raw=read(history/(name+'.json'),FILES[name])
    scan=read(work/(name+'.scan.json'))
    require(scan['raw']==FILES[name] and scan['checksum']==fingerprint(serialize(scan['rows']))
            and scan['code']==fingerprint(Path(__file__).with_name('fire_onset.py').read_bytes()),
            'Scan mismatch')
    wanted={r['digest']:r for r in raw if r.get('target',True)}
    result=[]
    for row in scan['rows']:
        source=wanted.pop(row['key'])
        require(source['stamp']==row['stamp'] and source['group']==row['group'],'View mismatch')
        result.append((source,row))
    require(not wanted,'Missing scans')
    return result


def transform(x,model):
    values=(np.asarray(x)-model['center'])/model['scale']
    return np.column_stack([np.ones(len(values)),np.clip(values,-4.,4.)])


def weights(x,y,weight):
    x=np.asarray(x)
    model=dict(center=x.mean(axis=0).tolist(),scale=np.maximum(.01,x.std(axis=0)).tolist())
    design=transform(x,model)
    penalty=np.eye(design.shape[1])*.012
    penalty[0,0]=0.
    weight=np.asarray(weight)/sum(weight)
    y=np.asarray(y)
    coef=np.zeros(design.shape[1])
    for _ in range(16):
        p=1/(1+np.exp(-np.clip(design@coef,-30.,30.)))
        jac=(design.T*weight)@(p-y)+penalty@coef
        hess=(design.T*(weight*p*(1-p)))@design+penalty
        delta=np.linalg.solve(hess,jac)
        coef-=delta
        if np.max(abs(delta))<1e-6:
            break
    model.update(coef=coef.tolist())
    return model


def fit(examples):
    records=[]
    for raw,row in examples:
        if raw['t']>180 or not row['choices']:
            continue
        gt=raw['box']
        require(bool(gt)==(raw['t']>=0),'Unknown target')
        best=max(row['choices'],key=lambda x:iou(x['box'],gt))
        for anchor in row['choices']:
            # Ignore alternative overlapping proposals rather than treating them as known negatives.
            quality=iou(anchor['box'],gt)
            if quality>.1 and (anchor is not best or quality<.25):
                continue
            records.append((raw['group'],anchor,gt if quality>=.25 else None))
    counts=Counter((g,bool(t)) for g,a,t in records)
    n=Counter(cls for g,cls in counts)
    require(min(n[True],n[False])>=5,'Too few development scenes')
    classifier=weights([a['features'] for g,a,t in records],[bool(t) for g,a,t in records],
                       [1/(counts[g,bool(t)]*n[bool(t)]) for g,a,t in records])
    positives=[(g,a,t) for g,a,t in records if t]
    return dict(rank=classifier,n=len(records),positive=len(positives))


def top(row,model):
    if not row['choices']:
        return dict(score=0.,box=None)
    rank=model['rank']
    scores=transform([a['features'] for a in row['choices']],rank)@rank['coef']
    i=int(scores.argmax())
    item=row['choices'][i]
    # Require spatial support. The proportion of pixels above the recent
    # scatter floor penalizes isolated bright pixels or edge/bird motion.
    odds=scores[i]+1.5*np.log(.1+item['features'][41])
    return dict(score=float(1/(1+np.exp(-odds))),box=item['box'])


def calibration(examples,model):
    return [top(row,model)['score'] for r,row in examples if r['t']<0 and row['state']=='ready']


def train(history,work):
    train,valid=[data(history,work,n) for n in ('train','valid')]
    for field in ('group','site','event','digest'):
        require(not ({r[field] for r,_ in train}&{r[field] for r,_ in valid}),'Development overlap')
    model=fit(train)
    sites=sorted({r['site'] for r,_ in train})
    strengths=[]
    for i in range(5):
        held=set(sites[i::5])
        classifier=fit([(r,q) for r,q in train if r['site'] not in held])
        strengths.extend(calibration([(r,q) for r,q in train if r['site'] in held],classifier))
    other=calibration(valid,model)
    require(len(strengths)>500 and len(other)>=40,'Insufficient controls')
    model.update(cutoff=max(.5,max(strengths),max(other)),calibration=[len(strengths),len(other)])
    print('cutoff',model['cutoff'],model['calibration'],'sources',model['n'],model['positive'])
    return model


def seal(work,model):
    code={p.name:fingerprint(p.read_bytes()) for p in
          [Path(__file__).resolve(),Path(__file__).with_name('fire_onset.py')]}
    protocol=dict(model=model,code=code,inputs=FILES,metric='iou>=.5 per view; 0<=t<=60',
                  negative='pre_onset',policy='dual or supplement')
    lock(work/'plan.json',protocol)
    return protocol


def predict(work,history):
    plan=read(work/'plan.json')
    model=plan['model']
    seal(work,model)
    raw=read(history/'timeline.json',FILES['timeline'])
    for name in ('train','valid'):
        seen=read(history/(name+'.json'),FILES[name])
        for key in ('group','site','event','digest'):
            require(not ({r[key] for r in seen}&{r[key] for r in raw}),'Holdout overlap')
    outputs=[]
    for _,row in data(history,work,'timeline'):
        p=top(row,model)
        output={k:row[k] for k in ('key','group','stamp','state','history')}
        outputs.append(dict(output,**p,extra=p['box'] if p['score']>model['cutoff'] else None))
    lock(work/'forecast.json',dict(plan=fingerprint(serialize(plan)),rows=outputs,
                                   checksum=fingerprint(serialize(outputs))))


if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('history',type=Path)
    parser.add_argument('work',type=Path)
    parser.add_argument('action',choices=('train','predict'))
    args=parser.parse_args()
    if args.action=='train':
        seal(args.work,train(args.history,args.work))
    else:
        predict(args.work,args.history)

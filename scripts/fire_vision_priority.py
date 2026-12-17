"""Out-of-site retrospective review prioritization. No action or suppression threshold."""
from collections import defaultdict
from datetime import date
import argparse
import os
from pathlib import Path
import numpy as np
from scipy.optimize import minimize
from scipy.special import expit

from scripts.fire_pair_data import freeze
from scripts.fire_localization import normalize
from scripts.fire_vision_cache import frames,index,load_chunk
from scripts.fire_vision_compare import fit
from scripts.fire_vision_predict import read

SOURCES=('external.inputs','new','controls')


def unit(x):
    return x/max(1.e-6,float(np.linalg.norm(x)))


def descriptor(features,box,confidence):
    h,w,d=features.shape
    l,t,r,b=normalize(box)
    x,y=(l+r)*w*.5,(t+b)*h*.5
    rx,ry=max(.8,(r-l)*w*.5),max(.8,(b-t)*h*.5)
    xx=(np.arange(w)+.5-x)/rx
    yy=(np.arange(h)+.5-y)/ry
    dist=yy[:,None]**2+xx[None,:]**2
    inside=dist<=1.25
    ring=(dist>1.25)&(dist<=4.5)
    core=features[inside].astype(np.float32).mean(0)
    env=features[ring].astype(np.float32).mean(0) if ring.any() else features.mean((0,1),dtype=np.float32)
    z=np.r_[unit(core),unit(core-env),float(confidence)-.5]
    if not np.isfinite(z).all():
        raise ValueError('Invalid crop features')
    return z.astype(np.float64)


def population(root,work):
    timeline=root/'烟羽专用训练'/'history'
    fine=timeline.parent/'fine1'
    review=read(work/'local'/'review.json')
    policies=[]
    for source in SOURCES:
        reference={'new':fine/'new.baseline.json','controls':fine/'controls.json',
                   'external.inputs':timeline/'external.baseline.json'}[source]
        by_key={r['key']:r for r in read(reference)}
        marks={r['key']:r for r in review[source]}
        raw={r['key']:r['items'][0]['score'] for r in read(work/'local'/(source+'.predictions.json'))['outputs']}
        _,rows=frames(root,source)
        for path,keys,_ in index(work,source,rows):
            if not any(marks[k]['augmented'] for k in keys):
                continue
            z=load_chunk(path,keys)
            for k,grid in zip(keys,z,strict=True):
                sample=marks[k]
                if not sample['augmented']:
                    continue
                old=by_key[k]
                score=old['primary'] if source=='controls' else old['score']
                confidence=score if sample['dual'] else raw[k]
                if not 0<=confidence<=1:
                    raise ValueError('Unexpected confidence')
                when=sample['group'][-10:]
                if sample['dual']!=(old['review'] if source=='controls' else old['dual']):
                    raise ValueError('Mismatched prompt')
                policies.append(dict(key=k,site=sample['site'],day=date.fromisoformat(when).toordinal(),
                    existing=bool(sample['dual']),smoke=bool(sample['gt']),
                    located=fit(sample['augmented'],sample['gt']),raw=confidence,
                    descriptor=descriptor(grid,sample['augmented'],confidence)))
    if len({p['key'] for p in policies})!=len(policies):
        raise ValueError('Repeated prompt')
    return policies


def split(samples,site):
    held=[i for i,r in enumerate(samples) if r['site']==site]
    blocked={samples[i]['day']+gap for i in held for gap in (-1,0,1)}
    train=[i for i,r in enumerate(samples) if r['site']!=site and r['day'] not in blocked]
    if len({samples[i]['smoke'] for i in train})!=2 or not held:
        raise ValueError('Cannot form disjoint validation')
    return train,held


def rank(x,y,features):
    # Equal weight per class, L2 penalty fixed across folds. No event time,
    # station name, region size, source-set identity or answer in features.
    weight=np.where(y==1,.5/y.sum(),.5/(len(y)-y.sum()))
    def fn(params):
        z=x@params[:-1]+params[-1]
        residual=(expit(z)-y)*weight
        cost=weight@(np.logaddexp(z,0.)-z*y)+.001*np.square(params[:-1]).sum()
        return cost,np.r_[x.T@residual+.002*params[:-1],residual.sum()]
    model=minimize(fn,np.zeros(x.shape[1]+1),method='L-BFGS-B',jac=True)
    if not model.success or not np.isfinite(model.x).all():
        raise ValueError('Fit failed')
    return expit(features@model.x[:-1]+model.x[-1])


def predict(data):
    if len({v['key'] for v in data})!=len(data):
        raise ValueError('Repeated case')
    matrix=np.stack([r['descriptor'] for r in data])
    assignments=[]
    results={}
    for site in sorted({r['site'] for r in data}):
        train,held=split(data,site)
        y=np.array([data[i]['smoke'] for i in train],float)
        scores=rank(matrix[train],y,matrix[held])
        assignments.append(dict(site=site,train=len(train),held=len(held),positives=int(y.sum())))
        for i,value in zip(held,scores,strict=True):
            results[data[i]['key']]=float(value)
    if len(results)!=len(data):
        raise ValueError('Incomplete camera coverage')
    return assignments,[dict(**{k:v for k,v in r.items() if k!='descriptor'},score=results[r['key']]) for r in data]


def stats(rows,by):
    ordered=sorted(rows,key=lambda r:(-r[by],r['key']))
    ranks=[i for i,row in enumerate(ordered,1) if row['smoke']]
    valid=[i for i,row in enumerate(ordered,1) if row['located']]
    if not ranks:
        return dict(n=len(rows),positive=0)
    first=(len(ordered)+1)//2
    negatives=[row[by] for row in ordered if not row['smoke']]
    pos=[row[by] for row in ordered if row['smoke']]
    wins=sum((x>y)+.5*(x==y) for x in pos for y in negatives)
    return dict(n=len(rows),positive=len(ranks),located=len(valid),
        auc=round(wins/(len(pos)*len(negatives)),4) if negatives else None,
        top_half_n=first,top_half=sum(i<=first for i in ranks),
        top_half_located=sum(i<=first for i in valid),
        read_until_95=ranks[int(np.ceil(.95*len(ranks)))-1],last_positive=max(ranks))


def report(rows):
    result={by:stats(rows,by) for by in ('raw','score')}
    sites=defaultdict(list)
    for r in rows:
        sites[r['site']].append(r)
    result['sites']={s:{k:stats(v,k) for k in ('raw','score')} for s,v in sorted(sites.items())}
    return result


def run(root,work):
    records=population(root,work)
    for key,items in [('existing',[r for r in records if r['existing']]),('expanded',records)]:
        folds,out=predict(items)
        freeze(work/'local'/(key+'.order.json'),dict(splits=folds,outputs=out))
        measurements=report(out)
        freeze(work/'local'/(key+'.summary.json'),measurements)
        for name in ('raw','score'):
            print(key,name,*list(measurements[name].values()))


if __name__=='__main__':
    os.umask(0o077)
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('root',type=Path)
    p.add_argument('work',type=Path)
    run(**vars(p.parse_args()))

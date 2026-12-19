"""Offline assessment only. Consume already opened HPWREN replays, never working cameras."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
from time import perf_counter
import zlib

import cv2
import numpy as np

from scripts import fire_ring as ring
from scripts.fire_codec_baseline import load
from scripts.fire_codec_pairs import inputs,source
from scripts.fire_feature_maps import seal,checked,store
from scripts.fire_native_windows import __file__ as registration
from scripts.fire_prior_cues import require

INDEX = 'e0b66868a029cbbb6f95e17323f84daa45a7c14cd67bd07b64532acb857630e8'
DAYS = '265a5d077dd6962d43029aba36b0b1c70331cc40036e50e8f173e8e5f77f9ee7'
BASE = '68172cccf58592eb1f8d0207010a49648a57e1e0e92f060789c2be9783842c0e'
SEED = 34017
BLOCK = 90


def setup(root, prior):
    parts = source(root)
    # One camera day in the pressure test can never contribute even another view at fit time.
    excluded = {r['event'] for r in parts['train'] if r['site']=='bh'}
    opened = load(root,prior,INDEX,DAYS)
    for name in ('train','valid'):
        encoded = inputs(prior/'data', INDEX, name, parts[name])
        for item,r in zip(encoded,parts[name],strict=True):
            item.update({k:r[k] for k in ('stamp','group','site')})
        if name=='train':
            take = [i for i,r in enumerate(parts[name]) if r['event'] not in excluded]
            encoded = [encoded[i] for i in take]
            parts[name] = [parts[name][i] for i in take]
        opened[name] = (prior/'data'/name,encoded)
    held = opened['days'][1]
    require({r['group'] for r in held}=={'bh-west'})
    for name,rows in parts.items():
        require(not any(r['site']=='bh' or r['event'] in ('20261203','20261204') for r in rows))
    for field in ('digest','watch'):
        seen = set()
        for folder,rows in opened.values():
            unique = {r[field] for r in rows}
            require(not unique.intersection(seen))
            seen.update(unique)
    return opened,parts


def chunks(rows):
    by_view = defaultdict(list)
    for idx,r in enumerate(rows):
        by_view[r['group']].append(idx)
    for indexes in by_view.values():
        indexes.sort(key=lambda i:rows[i]['stamp'])
        stamps = [rows[i]['stamp'] for i in indexes]
        require(len(set(stamps))==len(stamps))
        for start in range(0,len(indexes),BLOCK):
            at = stamps[start]
            warm = [i for i in indexes[:start] if at-rows[i]['stamp']<=max(ring.LAGS)+ring.MARGIN]
            yield warm,indexes[start:start+BLOCK]


def process(folder,rows,warm,batch):
    cache,records = [],[]
    for i in warm+batch:
        row = rows[i]
        raw = checked(folder/(row['digest']+'.watch.jpg'),row['watch'])
        scene = ring.image(raw,row['size'],row['stamp'],row['watch'])
        cache = [s for s in cache if scene.stamp-s.stamp<=max(ring.LAGS)+ring.MARGIN]
        if i in batch:
            began = perf_counter()
            status,refs,values = ring.score_frame(scene,cache)
            records.append(dict(i=i,watch=scene.digest,state=status,refs=refs,
                                points=[] if values is None else values.tolist(),
                                ms=round((perf_counter()-began)*1000,2)))
        cache.append(scene)
    return records


def key():
    return dict(index=INDEX,days=DAYS,cv=cv2.__version__,numpy=np.__version__,
                detector=sha256(Path(ring.__file__).read_bytes()).hexdigest(),
                tracking=sha256(Path(registration).read_bytes()).hexdigest(),
                policy='chronological-same-view-without-bh-v1',block=BLOCK)


def plan(opened):
    for name in ('train','valid','timeline','days'):
        _,rows = opened[name]
        for pos,(warm,indices) in enumerate(chunks(rows)):
            yield f'{name}-{pos:03}',name,warm,indices


def extract(opened,output,workers=8):
    cv2.setNumThreads(1)
    folder = output/'samples'
    binding = seal(folder/'policy.json',key())

    def run(job):
        filename,name,warm,indices = job
        path = folder/(filename+'.z')
        meta = path.with_suffix('.json')
        src,rows = opened[name]
        if meta.exists():
            receipt = json.loads(meta.read_bytes())
            require(receipt['binding']==binding and receipt['indices']==indices)
            checked(path,receipt['file'])
        else:
            if path.exists():
                # Interrupted before writing its proof. Recompute this one private chunk.
                path.unlink()
            records = process(src,rows,warm,indices)
            pin = store(path,zlib.compress(json.dumps(records,allow_nan=False,
                                                       separators=(',',':')).encode(),level=1))
            seal(meta,dict(binding=binding,indices=indices,file=pin))
        return filename,sha256(meta.read_bytes()).hexdigest()

    receipts = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for name,pin in pool.map(run,plan(opened)):
            receipts[name]=pin
            if len(receipts)%10==0:
                print('completed',len(receipts),name,flush=True)
    print('sample index',seal(folder/'index.json',dict(binding=binding,files=receipts)),flush=True)


def observations(opened,output,pin):
    folder = output/'samples'
    index = json.loads(checked(folder/'index.json',pin))
    require(json.loads(checked(folder/'policy.json',index['binding']))==key())
    for filename,name,warm,indices in plan(opened):
        path = folder/(filename+'.z')
        receipt = json.loads(checked(path.with_suffix('.json'),index['files'][filename]))
        require(receipt['binding']==index['binding'] and receipt['indices']==indices)
        block = json.loads(zlib.decompress(checked(path,receipt['file'])))
        rows = opened[name][1]
        past = {rows[i]['stamp'] for i in warm}
        for row,i in zip(block,indices,strict=True):
            item = rows[i]
            require(row['i']==i and row['watch']==item['watch'] and
                    all(t in past and t<item['stamp'] for t in row['refs']))
            past.add(item['stamp'])
            values = np.asarray(row.pop('points'),np.float32).reshape(-1,ring.FIELDS)
            require(np.isfinite(values).all() and (row['state']=='ok')==bool(len(values)))
            yield name,row,values

ARMS = ('light','balanced','both')


def choose(points,arm):
    # Each scale has a separate rank for ordinary peaks and energy-only peaks.
    if arm=='light':
        return points[points[:,27]==0]
    if arm=='balanced':
        return points[points[:,25]<ring.KEEP//2]
    require(arm=='both')
    return points


def features(points,arm):
    # Drop position and image dimensions. Light has no access to energy statistics.
    if arm=='light':
        return np.column_stack((points[:,4:27],points[:,33:]))
    return points[:,4:]


def background(labels):
    first = {}
    for r in labels:
        start = r['stamp']-r['t']
        first[r['event']] = min(first.get(r['event'],start),start)
    return {i for i,r in enumerate(labels) if r['t']<0 and not r['box']
            and r['stamp']<=first[r['event']]-300}


def targets(points,truth):
    l,t,r,b = truth
    require(0<=l<r<=1 and 0<=t<b<=1)
    offset = ([(l+r)*.5,(t+b)*.5]-points[:,:2])/points[:,2:4]
    scale = [r-l,b-t]/points[:,2:4]
    ok = (np.all(np.abs(offset)<=.44*scale,axis=1) &
          (np.abs(offset).max(1)<=1.75) & (scale.max(1)<7.) & (scale.min(1)>.28))
    return ok,np.column_stack((offset,np.log(scale)))


def train(arm,rows,samples):
    from sklearn.ensemble import ExtraTreesClassifier,ExtraTreesRegressor
    positive,negative,regions,weights = [],[],[],[]
    before = background(rows)
    for i,(_,data) in enumerate(samples):
        target = rows[i]
        if not target['target']:
            continue
        points = choose(data,arm)
        if not len(points):
            continue
        if i in before:
            negative.append(features(points,arm))
        elif target['box']:
            require(target['t']>=0)
            valid,values = targets(points,target['box'])
            if valid.any():
                positive.append(features(points[valid],arm))
                regions.append(values[valid])
                # Avoid giving more weight to larger plumes with more peaks.
                weights.extend([(4 if target['t']<=60 else 1)/valid.sum()]*int(valid.sum()))
    require(len(positive)>10 and len(negative)>10)
    x,y = np.concatenate(positive),np.concatenate(negative)
    opts = dict(n_estimators=128,max_depth=18,min_samples_leaf=3,random_state=SEED,n_jobs=6,max_features=.4)
    clf = ExtraTreesClassifier(**opts)
    bound = ExtraTreesRegressor(**opts)
    w = np.array(weights,dtype=float)
    clf.fit(np.vstack((x,y)),np.r_[np.ones(len(x)),np.zeros(len(y))],
            sample_weight=np.r_[w*len(y)/w.sum()*.25,np.ones(len(y))])
    bound.fit(x,np.concatenate(regions),sample_weight=w)
    return clf,bound,dict(marked_frames=len(positive),background_frames=len(negative),
                          positive=len(x),negative=len(y))


def infer(samples,arm,clf,bound):
    picks = [choose(x,arm) for _,x in samples]
    counts = np.array([len(x) for x in picks])
    values = np.concatenate(picks)
    require(len(values)>0)
    scores = clf.predict_proba(features(values,arm))[:,1]
    winners = []
    results = [None]*len(picks)
    for idx,(n,start) in enumerate(zip(counts,counts.cumsum()-counts,strict=True)):
        if n:
            winners.append((idx,int(start+scores[start:start+n].argmax())))
    rows = [j for _,j in winners]
    offsets = bound.predict(features(values[rows],arm))
    for (idx,j),rel in zip(winners,offsets,strict=True):
        anchor = values[j]
        center = anchor[:2]+anchor[2:4]*rel[:2]
        size = anchor[2:4]*np.exp(rel[2:])*.5
        box = np.clip(np.r_[center-size,center+size],0,1)
        if box[2]>box[0] and box[3]>box[1]:
            results[idx] = dict(score=round(float(scores[j]),7),box=box.tolist(),rank=int(anchor[25]),
                                energy=bool(anchor[27]))
    return results


def threshold(scores,labels):
    require(len(scores)==len(labels))
    active = [scores[i]['score'] for i in sorted(background(labels)) if scores[i]]
    require(len(active)>10)
    return max(active),len(active)


def materialize(opened,output,pin):
    result = {k:[None]*len(r) for k,(_,r) in opened.items()}
    for name,row,points in observations(opened,output,pin):
        i = row['i']
        require(result[name][i] is None)
        result[name][i] = (row,points)
    require(all(all(items) for items in result.values()))
    return result


def fit(parts,samples,output,pin):
    import sklearn
    method = dict(source=pin,seed=SEED,version=sklearn.__version__,arms=list(ARMS),
                  script=sha256(Path(__file__).read_bytes()).hexdigest())
    config = seal(output/'method.json',method)
    receipts = {}
    for arm in ARMS:
        clf,bound,record = train(arm,parts['train'],samples['train'])
        valid = infer(samples['valid'],arm,clf,bound)
        limit,n = threshold(valid,parts['valid'])
        fixed = seal(output/(arm+'-calibration.json'),dict(method=config,training=record,
                       calibration=valid,count=n,limit=limit))
        print(arm,record,'limit',limit,'background',n,flush=True)
        # Research only. No executable pickles, registry or working database.
        estimates = {part:infer(samples[part],arm,clf,bound) for part in ('timeline','days')}
        receipts[arm] = seal(output/(arm+'-scores.json'),dict(method=config,calibration=fixed,
                              predictions=estimates))
    print('score index',seal(output/'scores.json',dict(method=config,files=receipts)),flush=True)

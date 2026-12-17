"""Rank change across all anchors, including those suppressed by the single-image detector."""
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path
from time import perf_counter
import argparse
import io
import json
import os

import cv2
import numpy as np
from scripts import fire_feature_maps as maps
from scripts.fire_plume_inputs import partition
from scripts.fire_rise_inputs import history

PICKS = 192
CURRENT = 25
LAGS = 3
STEPS = np.repeat(np.array([8.,16.,32.], dtype=np.float32), [s*s for s in maps.SIZES])


def spatial(values):
    """Allow a one-cell registration error at each resolution separately."""
    result = np.empty_like(values)
    start = 0
    for side in maps.SIZES:
        stop = start + side*side
        plane = values[start:stop].reshape(side, side)
        result[start:stop] = cv2.dilate(plane, np.ones((3,3),np.uint8)).ravel()
        start = stop
    return result


def select(raw, past, geo):
    if len(past)!=LAGS or any(p.shape!=raw.shape for p in past) or not np.isfinite(raw).all():
        raise ValueError('Need three matching histories')
    left,top,w,h = geo
    cx,cy,width,height,logit = raw[:5]
    valid = ((cx>=left)&(cx<left+w)&(cy>=top)&(cy<top+h)&
             (width>2)&(height>2)&(width<.55*w)&(height<.55*h))
    previous = np.stack([p[4] for p in past])
    near = np.stack([spatial(row) for row in previous])
    stable = np.median(near,axis=0)
    novelty = np.zeros(maps.COUNT,np.float32)
    for old in past:
        diff = raw[5:] - old[5:]
        novelty += np.sum(diff*diff,axis=0)
    novelty = np.sqrt(novelty/(maps.KEEP*LAGS))
    change = logit-stable
    # One absolute and two change-based queues. No minimum single-image score.
    scores = [logit, .25*logit+change, novelty]
    available = np.flatnonzero(valid)
    if len(available)<PICKS:
        raise ValueError('Missing usable anchors')
    orders = [available[np.argsort(-score[available],kind='stable')[:PICKS]] for score in scores]
    # Duplicate positions stay only once. Pad with the strongest unused conventional features.
    ids = np.unique(np.concatenate(orders))
    if len(ids)<PICKS*3:
        more = np.setdiff1d(available,ids,assume_unique=True)
        pad = more[np.argsort(-logit[more],kind='stable')[:3*PICKS-len(ids)]]
        ids = np.r_[ids,pad]
    if len(ids)!=3*PICKS:
        raise ValueError('Too few anchors for calibration')
    steps = STEPS[ids]
    xy = raw[:2,ids]
    wh = raw[2:4,ids]
    positions = (xy-np.float32([[left],[top]]))/np.float32([[w],[h]])
    ext = wh/np.float32([[w],[h]])
    boxes = np.vstack([positions-ext/2,positions+ext/2]).clip(0,1).T
    local = spatial(logit)
    current = np.vstack([raw[5:,ids],logit[ids],logit[ids]-local[ids],
                         logit[ids]-logit[available].max(),np.log(wh/steps),
                         steps==8,steps==16,steps==32,np.log(wh[0]/wh[1])])
    if current.shape[0]!=CURRENT:
        raise ValueError('Changed feature layout')
    old = np.stack([p[5:,ids] for p in past])
    delta = raw[5:,ids]-old.mean(axis=0)
    centered = logit[ids]-near[:,ids]
    motion = [(xy-p[:2,ids])/steps for p in past]
    scales = [np.log((wh+.5)/(p[2:4,ids]+.5)) for p in past]
    temporal = np.vstack([delta,old.std(axis=0),centered,logit[ids]-previous[:,ids],
                          near[:,ids].std(axis=0),novelty[ids],np.min(centered,axis=0),
                          change[ids]-change[available].max(),*motion,*scales])
    data = np.column_stack([current.T,temporal.T]).clip(-40,40).astype(np.float16)
    if not np.isfinite(data).all():
        raise ValueError('Invalid comparison')
    return data, boxes.astype(np.float32)


def signature(folder,part,frames):
    recipe = maps.digest((folder/'recipe.json').read_bytes())
    raw = (folder/(part+'.json')).read_bytes()
    obj = json.loads(raw)
    if obj['recipe']!=recipe or obj['data']!=maps.FILES[part][2]:
        raise ValueError('Feature subset changed')
    for sample, row in zip(frames,obj['rows'],strict=True):
        if row['key']!=sample['digest'] or row['recipe']!=recipe:
            raise ValueError('Different model or frame')
    return maps.digest(raw), {row['key']:row for row in obj['rows']}


def describe(seq):
    rows=[]
    for k,row in enumerate(seq):
        indices=history(seq,k)
        rows.append(dict(key=row['digest'],refs=[seq[i]['digest'] for i in indices]))
    return rows


def group(folder,out,seq,records,pin):
    expected=describe(seq)
    name=maps.digest(seq[0]['group'].encode())[:24]
    dest=out/(name+'.npz')
    info=out/(name+'.json')
    if info.exists():
        obj=json.loads(info.read_bytes())
        if obj['pin']!=pin or obj['sequence']!=expected:
            raise ValueError('Changed history or features')
        maps.checked(dest,obj['sha'])
        return obj
    @lru_cache(maxsize=12)
    def fetch(key):
        blob=maps.checked(folder/'cache'/(key+'.npy'),records[key]['sha'])
        return np.load(io.BytesIO(blob),allow_pickle=False).astype(np.float32)
    vectors,boxes,times=[],[],[]
    for row in expected:
        if not row['refs']:
            continue
        now=perf_counter()
        key=row['key']
        geo=records[key]['geo']
        if any(records[ref]['geo']!=geo for ref in row['refs']):
            raise ValueError('Changed camera geometry')
        vector,box=select(fetch(key),[fetch(ref) for ref in row['refs']],geo)
        vectors.append(vector)
        boxes.append(box)
        times.append(round((perf_counter()-now)*1000,3))
    stream=io.BytesIO()
    np.savez(stream,vectors=np.asarray(vectors),boxes=np.asarray(boxes))
    obj=dict(pin=pin,name=name,sequence=expected,ms=times,sha=maps.store(dest,stream.getvalue()))
    maps.seal(info,obj)
    return obj


def build(root,folder,part,workers):
    cv2.setNumThreads(1)
    frames=maps.manifest(root,part)
    checksum,records=signature(folder,part,frames)
    output=folder/'contrast'/part
    from scripts import fire_rise_inputs
    pin=maps.seal(output/'recipe.json',dict(samples=checksum,
        source=[maps.digest(Path(p).read_bytes()) for p in (__file__,fire_rise_inputs.__file__)]))
    batches=partition(frames)
    # Keep the two full-day sequences in order with unbroken history.
    with ThreadPoolExecutor(max_workers=workers) as executor:
        groups=list(executor.map(lambda seq:group(folder,output,seq,records,pin),batches))
    counts=sum(len(g['ms']) for g in groups)
    print(part,len(frames),counts,maps.seal(output/'index.json',dict(groups=groups,pin=pin)),flush=True)


def load(root,folder,part):
    output=folder/'contrast'/part
    index=json.loads((output/'index.json').read_bytes())
    seqs=partition(maps.manifest(root,part))
    for seq,item in zip(seqs,index['groups'],strict=True):
        if (index['pin']!=item['pin'] or describe(seq)!=item['sequence']
                or maps.digest(seq[0]['group'].encode())[:24]!=item['name']):
            raise ValueError('Different ordered samples')
        buf=maps.checked(output/(item['name']+'.npz'),item['sha'])
        with np.load(io.BytesIO(buf),allow_pickle=False) as data:
            vec,boxes=data['vectors'],data['boxes']
        valid=[x for x in item['sequence'] if x['refs']]
        for row,features,coords in zip(valid,vec,boxes,strict=True):
            yield row['key'],features,coords


if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('folder',type=Path)
    parser.add_argument('parts',nargs='+',choices=maps.FILES)
    parser.add_argument('--workers',type=int,default=4,choices=range(1,9))
    args=parser.parse_args()
    for part in args.parts:
        build(args.root,args.folder,part,args.workers)

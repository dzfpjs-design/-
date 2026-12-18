"""Causal high-resolution detector embeddings. All valid image cells can predict a plume center."""
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path
import io
import json

import numpy as np
from scripts import fire_feature_maps as maps
from scripts import fire_feature_contrast as history
from scripts.fire_plume_inputs import partition
from scripts.fire_rise_train import eligible

DIM=160
STEP=8
DEV=('train','valid','learn','ridge')
OLD=tuple(maps.SOURCES)
SHIFT=('ihvy-n','chino-n','sedgwick-n','signal-n')
INCIDENT=('near','coast')
DIRECTORY='季节值守'
RESULT='烟羽中心'


def archive(root,part):
    if part in maps.FILES:
        folder=root/'时序特征定位'
        spec=json.loads((folder/(part+'.json')).read_bytes())
        photos=maps.manifest(root,part)
        if spec['data']!=maps.FILES[part][2]:
            raise ValueError('Unexpected source')
    elif part=='external':
        folder=root/DIRECTORY/'境外特征'
        photos=json.loads(maps.checked(folder/'inputs.json',
            'f1a8abc67521ee4d91c1f96fcf106c98a3f2a8adcff32b8b308ffaba5a7844cc'))['frames']
        refs=json.loads(maps.checked(folder/'refs.json',
            '2682c4d0b1ba5cb72c5db2b8b26a73f43d874a0dd0e3b6abe54734dc4298124c'))
        index={row['key']:row for row in refs}
        recs={f['digest']:json.loads((folder/'cache'/(f['digest']+'.json')).read_bytes()) for f in photos}
        for group in partition(photos):
            past={}
            for frame in group:
                refs=index[frame['digest']]['refs']
                if refs:
                    for prior,(lo,hi) in zip(refs,((20,122),(123,240),(241,440)),strict=True):
                        if prior not in past or not lo<=frame['stamp']-past[prior]<=hi:
                            raise ValueError('Different past exposure')
                past[frame['digest']]=frame['stamp']
        return folder,photos,index,recs
    else:
        from scripts.fire_season_cache import read
        folder=root/DIRECTORY/'固定机位/特征'
        spec=json.loads((folder/(part+'.json')).read_bytes())
        photos=read(folder.parent,part)
        if photos!=spec['images']:
            raise ValueError('Changed camera index')
    if spec['recipe']!=maps.digest((root/'时序特征定位/recipe.json').read_bytes()):
        raise ValueError('Different feature extractor')
    recs={}
    for f,x in zip(photos,spec['rows'],strict=True):
        if x['key']!=f['digest'] or x['recipe']!=spec['recipe']:
            raise ValueError('Feature order changed')
        recs[f['digest']]=x
    index={x['key']:x for group in partition(photos) for x in history.describe(group)}
    return folder,photos,index,recs


def identity(root,part):
    folder,photos,index,recs=archive(root,part)
    payload=[(f['digest'],f['group'],f['stamp'],index[f['digest']]['refs'],recs[f['digest']]['sha'],
              recs[f['digest']]['geo']) for f in photos]
    return maps.digest(json.dumps(payload,sort_keys=True).encode())


def field(now,previous):
    if len(previous)!=3 or any(x.shape!=now.shape for x in previous):
        raise ValueError('Three historical maps required')
    planes=[]
    offset=0
    for stride,side in enumerate(maps.SIZES):
        end=offset+side*side
        def layer(x):
            return x[4:,offset:end].reshape(-1,side,side).astype(np.float32)
        cur=layer(now)
        a,b,c=map(layer,previous)
        mean=(a+b+c)/3
        # The raw logits survive even for cells with near-zero detection probability.
        planes_here=[cur[0:1],(cur-mean)[:1],(cur-a)[:1],(cur-c)[:1],
                     np.abs(b[0:1]-c[0:1]),np.sqrt(np.mean((cur[1:]-mean[1:])**2,axis=0,keepdims=True))]
        if stride==0:
            planes_here.extend([cur[1:],cur[1:]-mean[1:]])
            geometry=now[:4,:end].astype(np.float32).reshape(4,side,side)/STEP
            xx=np.arange(side,dtype=np.float32)+.5
            geometry[0]-=xx[None,:]
            geometry[1]-=xx[:,None]
            geometry[2:]=np.log(geometry[2:].clip(.01))
            planes_here.append(geometry)
        merged=np.concatenate(planes_here)
        if stride:
            k=2**stride
            merged=merged.repeat(k,axis=1).repeat(k,axis=2)
        planes.append(merged)
        offset=end
    values=np.concatenate(planes).astype(np.float16)
    if not np.isfinite(values).all():
        raise ValueError('Non-finite activation')
    return values


def sequence(group,source,index,recs,select=None):
    @lru_cache(maxsize=12)
    def read(key):
        blob=maps.checked(source/'cache'/(key+'.npy'),recs[key]['sha'])
        return np.load(io.BytesIO(blob),allow_pickle=False)
    allowed=set()
    for image in group:
        key=image['digest']
        refs=index[key]['refs']
        if refs and (len(set(refs))!=3 or not allowed.issuperset(refs)
                     or any(recs[ref]['geo']!=recs[key]['geo'] for ref in refs)):
            raise ValueError('Invalid image history')
        allowed.add(key)
        if refs and (select is None or key in select):
            yield key,field(read(key),[read(k) for k in refs]),recs[key]['geo']


def development(root,part):
    if part not in DEV:
        raise ValueError('Evaluation images cannot be used for training')
    folder,photos,index,recs=archive(root,part)
    if part in ('train','valid'):
        rows=maps.manifest(root,part,labels=True)
        allowed=eligible(rows)
        metadata={r['digest']:r for r in rows if r['digest'] in allowed and
                  (part=='train' or r['site'] in ('bl','mg'))}
    else:
        metadata={r['digest']:r for r in photos}
    def consume(group):
        result=[]
        for key,tensor,geo in sequence(group,folder,index,recs,metadata):
            item=metadata[key]
            if part=='learn':
                # Unlabelled frames inform normalisation only; never optimize an absence label.
                start=int(key[:4],16)
                yy,xx=(np.arange(DIM)+.5)*STEP,(np.arange(DIM)+.5)*STEP
                x,y,w,h=geo
                ids=np.flatnonzero(((yy[:,None]>=y)&(yy[:,None]<y+h)&(xx[None]>=x)&(xx[None]<x+w)).ravel())
                result.append(tensor.reshape(len(tensor),-1)[:,ids[start%53::53]].astype(np.float32))
            else:
                result.append((key,tensor,geo,item.get('t'),item.get('box')))
        return result
    with ThreadPoolExecutor(4) as pool:
        return [entry for batch in pool.map(consume,partition(photos)) for entry in batch]


def normalize(samples):
    v=np.concatenate(samples,axis=1)
    avg=np.mean(v,axis=1,dtype=np.float64).astype('f')
    scale=np.std(v,axis=1,dtype=np.float64).astype('f').clip(.08)
    return avg,scale

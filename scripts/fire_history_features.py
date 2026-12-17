"""Rank candidate regions by model agreement, recurrence, and local scene change."""
import argparse
from pathlib import Path
import os

import cv2
import numpy as np

from scripts.fire_history_views import (packets, digest, sequence, sample_plan,
                                      fingerprint, images, freeze, read)


def overlap(a,b):
    """Pairwise IoU, including empty lists of detections."""
    u=a[:,None,:]
    width=np.maximum(0.,np.minimum(u[:,:,2:],b[:,2:])-np.maximum(u[:,:,:2],b[:,:2]))
    common=np.prod(width,axis=2)
    denom=np.prod(u[:,:,2:]-u[:,:,:2],axis=2)+np.prod(b[:,2:]-b[:,:2],axis=1)
    return common/np.maximum(denom-common,1e-9)


def proposals(heads):
    """A single vote per head. High scoring peaks from a single scale cannot outvote other heads."""
    if len(heads)!=4:
        raise ValueError('Incomplete heads')
    candidates=np.array([x for h in heads for x in h],float).reshape(-1,5)
    if not len(candidates):
        return np.empty((0,4))
    priority=np.argsort(-candidates[:,0],kind='stable')
    available=np.ones(len(candidates),bool)
    boxes=candidates[:,1:]
    matrix=overlap(boxes,boxes)
    selected=[]
    slices=np.cumsum([0]+list(map(len,heads)))
    for i in priority:
        if not available[i] or candidates[i,0]<.033:
            continue
        compatible=available & (matrix[i]>=.32)
        chosen=[]
        for left,right in zip(slices,slices[1:]):
            part=np.where(compatible[left:right])[0]
            if len(part):
                chosen.append(left+int(part[0]))
        scores=candidates[chosen,0]
        selected.append(np.average(boxes[chosen],axis=0,weights=scores**2))
        available[compatible]=False
        if len(selected)==12:
            break
    return np.array(selected).reshape(-1,4)


def support(boxes,heads,offset):
    scores=[]
    ox,oy=offset
    for h in heads:
        if not h:
            scores.append(np.zeros(len(boxes)))
            continue
        array=np.asarray(h)
        iou=overlap(boxes,array[:,1:]+[ox,oy,ox,oy])
        scores.append((np.sqrt(iou)*array[:,0]).max(axis=1))
    return np.stack(scores,axis=1)


def align(gray,shift):
    x,y=shift
    return cv2.warpAffine(gray,np.float32([[1,0,x],[0,1,y]]),
                          gray.shape[::-1],borderMode=cv2.BORDER_REFLECT_101)


def scene(current,earlier,boxes):
    """Contrast the suspected plume against both surrounding terrain and past variability."""
    past=np.stack(earlier).astype('float32')
    median=np.median(past,axis=0)
    volatility=past.max(axis=0)-past.min(axis=0)
    change=current.astype('float32')-median
    gradient=np.abs(cv2.Laplacian(current,cv2.CV_32F,ksize=3))
    h,w=current.shape
    out=[]
    for l,t,r,b in boxes:
        x,y=int((l+r)*w/2),int((t+b)*h/2)
        rx=max(5,min(84,int((r-l)*w/2)))
        ry=max(5,min(84,int((b-t)*h/2)))
        u,v=max(0,x-2*rx),min(w,x+2*rx+1)
        i,j=max(0,y-2*ry),min(h,y+2*ry+1)
        gy,gx=np.ogrid[i:j,u:v]
        relative=np.maximum(abs(gy-y)/ry,abs(gx-x)/rx)
        inside=relative<=1.
        ring=relative>=1.38
        source=change[i:j,u:v]
        delta=source[inside]-np.median(source[ring])
        noise=volatility[i:j,u:v][inside]
        residual=np.abs(delta)
        ring_abs=np.median(np.abs(source[ring]-np.median(source[ring])))
        new_signal=np.maximum(0.,residual-noise*.65)
        out.append([np.log1p(np.median(noise)),np.log1p(np.median(residual)),
                    np.log1p(np.mean(new_signal)),np.mean(residual>noise+4),
                    np.mean(delta>noise+4),np.log1p(np.median(residual)/(1.+ring_abs)),
                    np.log1p(np.median(gradient[i:j,u:v][inside])),
                    np.mean(gradient[i:j,u:v][inside]>50.)])
    return np.array(out)


def describe(outputs,gray):
    if len(outputs)!=3:
        return 'history',[]
    if any(a['shift'] is None for a in outputs):
        return 'unstable',[]
    boxes=proposals(outputs[0]['heads'])
    if not len(boxes):
        return 'clear',[]
    current=gray[outputs[0]['new']]
    h,w=current.shape
    shift=np.zeros(2)
    past=[]
    matched=[]
    for o in outputs:
        matched.append(support(boxes,o['heads'],shift/[w,h]))
        shift+=o['shift']
        past.append(align(gray[o['old']],shift))
    now,near,far=matched
    prior=np.maximum(near,far)
    a,b=now.max(axis=1),prior.max(axis=1)
    widths=boxes[:,2:]-boxes[:,:2]
    blocks=[np.log(widths.clip(.001)),now,
            np.column_stack([a,now.mean(axis=1),now.min(axis=1),now.std(axis=1),
               (now>.16).sum(axis=1),np.minimum(now[:,::2].max(axis=1),now[:,1::2].max(axis=1)),
               b,prior.mean(axis=1),np.minimum(near.max(axis=1),far.max(axis=1)),
               a-b,now.mean(axis=1)-prior.mean(axis=1),a/(b+.15)]),
            scene(current,past,boxes)]
    features=np.column_stack(blocks)
    if not np.isfinite(features).all():
        raise ValueError('Non-finite change features')
    return 'ready',[dict(box=b.tolist(),features=f.tolist()) for b,f in zip(boxes,features,strict=True)]


def compute(root,items,outputs):
    photos=images(root,items)
    gray={s:cv2.cvtColor(v,cv2.COLOR_RGB2GRAY) for s,v in photos.items()}
    del photos
    pairs={(e['new'],e['old']):e for e in outputs}
    histories=sequence(items)
    result=[]
    for row in items:
        if not row.get('target',True):
            continue
        window=histories[row['stamp']]
        steps=[pairs[(a['stamp'],b['stamp'])] for a,b in zip(window,window[1:])]
        state,choices=describe(steps,gray)
        result.append(dict(key=row['digest'],stamp=row['stamp'],group=row['group'],state=state,
                           previous=[v['digest'] for v in window[1:]],choices=choices))
    return result


def process(root,folder,split,device,records=None):
    out=folder/'history'
    store=out/'features'
    store.mkdir(parents=True,exist_ok=True,mode=0o700)
    if records is None:
        records=sample_plan(folder,split)
    result=[]
    for items,outputs in packets(root,records,folder/'net1',out/'cache',device):
        token=fingerprint([digest(Path(__file__)),items,outputs])
        path=store/(token+'.json')
        if not path.exists():
            data=compute(root,items,outputs)
            freeze(path,dict(data=data,checksum=fingerprint(data)))
        record=read(path)
        if fingerprint(record['data'])!=record['checksum']:
            raise ValueError('Corrupt change features')
        result+=record['data']
    if split:
        freeze(out/(split+'.features.json'),result)
    return result


if __name__=='__main__':
    os.umask(0o077)
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('root',type=Path)
    p.add_argument('folder',type=Path)
    p.add_argument('split',choices=('train','valid','test'))
    p.add_argument('--device',choices=('cpu','mps','cuda'),default='cpu')
    process(**vars(p.parse_args()))

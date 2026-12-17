"""Frozen camera research: causal four-view inputs and per-frame candidate cache."""
from __future__ import annotations

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json
import math
import os

import cv2
import numpy as np
import torch

from scripts.fire_pair_data import freeze, nearest, sha
from scripts.fire_pair_eval import read
from scripts.fire_pair_model import ANCHOR, STRIDE, PlumeNet, prepare, view
from scripts.fire_pair_motion import MotionNet
from scripts.fire_pair_train import digest

PINS = ('810b613e8717f08786108b3d04f75d4605cf2ba93c600f6ca6e8acb32f5d9993',
        'e5807ee0429986faebd043090197d68c7d0c92a429d9301c5a97ae120a1d66b6')
SHAPES = ((1024,640),(1536,960))
MAX_PEAKS = 12


def fingerprint(obj):
    return sha(json.dumps(obj,sort_keys=True,allow_nan=False,separators=(',',':')).encode())


def configure(device):
    torch.set_num_threads(4)
    cv2.setNumThreads(1)
    return dict(sources={name:digest(Path(__file__).with_name(name+'.py')) for name in
                         ['fire_history_views','fire_pair_model','fire_pair_motion']},
                torch=str(torch.__version__),cv=cv2.__version__,numpy=np.__version__,
                device=device,models=list(PINS))


def models(work,device):
    paths=[work/'weights-40.pt', work/'motion/motion-40.pt']
    result=[]
    for cls,path,required in zip((PlumeNet,MotionNet),paths,PINS,strict=True):
        if digest(path)!=required:
            raise ValueError('Research weights unavailable or changed')
        m=cls()
        m.load_state_dict(torch.load(path,map_location='cpu',weights_only=True))
        result.append(m.eval().to(device))
    return result


def sequence(items):
    """Select only observations already available at that moment from one view."""
    result={}
    previous={}
    if len({r['group'] for r in items})!=1:
        raise ValueError('Mixed views')
    for item in items:
        stamp=item['stamp']
        if previous and stamp<=max(previous):
            raise ValueError('Bad capture order')
        window=[item]
        for pos in (1,2,3):
            old=nearest(previous,stamp-300*pos,45)
            if old is None or not 255<=window[-1]['stamp']-old<=345:
                break
            second=previous[old]
            if (second['size']!=item['size'] or
                    any(other['digest']==second['digest'] for other in window)):
                break
            window.append(second)
        result[stamp]=window
        previous[stamp]=item
    return result


def displacement(current,reference):
    """Map points from the earlier view into current pixels. Inhibit uncertain supplements."""
    if current.shape!=reference.shape or current.ndim!=2:
        return None
    corners=cv2.goodFeaturesToTrack(reference,180,.015,18)
    if corners is None or len(corners)<12:
        return None
    p,good,err=cv2.calcOpticalFlowPyrLK(reference,current,corners,None,winSize=(19,19),maxLevel=2)
    valid=(good[:,0]>0)&(err[:,0]<18.)
    if valid.sum()<max(10,len(corners)*.35):
        return None
    delta=(p-corners)[valid,0,:]
    shift=np.median(delta,axis=0)
    inliers=np.linalg.norm(delta-shift,axis=1)<1.8
    support=corners[valid,0,:][inliers]
    if (inliers.mean()<.65 or np.max(np.abs(shift))>6. or
            np.ptp(support[:,0])<current.shape[1]*.20):
        return None
    return np.median(delta[inliers],axis=0).tolist()


def peaks(raw):
    if not np.isfinite(raw).all():
        raise ValueError('Non-finite heatmap')
    logits=raw[0]
    h,w=logits.shape
    high=cv2.dilate(logits,np.ones((5,5),np.uint8))
    ys,xs=np.nonzero((logits==high)&(logits>=-5.))
    result=[]
    for idx in np.argsort(-logits[ys,xs],kind='stable')[:MAX_PEAKS]:
        i,j=int(ys[idx]),int(xs[idx])
        val,dx,dy,sw,sh=map(float,raw[:,i,j])
        x=(j+.5+np.clip(dx,-.5,.5))/w
        y=(i+.5+np.clip(dy,-.5,.5))/h
        rx=math.exp(max(-4.,min(4.,sw)))*ANCHOR/(2*w*STRIDE)
        ry=math.exp(max(-4.,min(4.,sh)))*ANCHOR/(2*h*STRIDE)
        result.append([1./(1+math.exp(-val)),float(max(0,x-rx)),float(max(0,y-ry)),
                       float(min(1,x+rx)),float(min(1,y+ry))])
    return result


def pair_keys(items):
    """Each old model output uses the very same two physical photos as the sliding window."""
    windows=sequence(items)
    keys={}
    for r in items:
        if not r.get('target',True):
            continue
        w=windows[r['stamp']]
        for current,old in zip(w,w[1:]):
            keys[(current['stamp'],old['stamp'])]=(current,old)
    return keys


def images(root,items):
    with ThreadPoolExecutor(4) as pool:
        return {r['stamp']:x for r,x in zip(items,pool.map(lambda i:view(root,i),items),strict=True)}


def evaluate(photos,keys,nets,device):
    gray={k:cv2.cvtColor(x,cv2.COLOR_RGB2GRAY) for k,x in photos.items()}
    outputs=[]
    for i,j in keys:
        outputs.append(dict(new=i,old=j,shift=displacement(gray[i],gray[j]),heads=[]))
    with torch.inference_mode():
        for size in SHAPES:
            for k in range(0,len(outputs),6):
                batch=outputs[k:k+6]
                def pair(r):
                    values=np.concatenate([photos[r['new']],photos[r['old']]],axis=2)
                    return values if size==SHAPES[0] else cv2.resize(values,size,interpolation=cv2.INTER_LINEAR)
                inp=prepare(torch.from_numpy(np.stack([pair(r) for r in batch])).to(device)).contiguous()
                for net in nets:
                    pred=net(inp).detach().cpu().numpy()
                    for r,arr in zip(batch,pred,strict=True):
                        r['heads'].append(peaks(arr))
    return outputs


def packets(root,items,work,output,device):
    output.mkdir(mode=0o700,parents=True,exist_ok=True)
    pin=configure(device)
    freeze(output/'model.json',pin)
    groups=defaultdict(list)
    for r in items:
        groups[r['group']].append(r)
    nets=None
    for index,(name,rows) in enumerate(sorted(groups.items()),1):
        rows.sort(key=lambda r:r['stamp'])
        identity=fingerprint([pin,rows])
        dest=output/(identity+'.json')
        keys=pair_keys(rows)
        if not dest.exists():
            if nets is None:
                nets=models(work,device)
            photos=images(root,rows)
            result=evaluate(photos,keys,nets,device)
            freeze(dest,dict(signature=identity,outputs=result,checksum=fingerprint(result)))
            del photos
        data=read(dest)
        outputs=data['outputs']
        if (data['signature']!=identity or data['checksum']!=fingerprint(outputs)
                or list(keys)!=[(a['new'],a['old']) for a in outputs]):
            raise ValueError('Changed proposal cache')
        print('processed',index,'/',len(groups),len(outputs),flush=True)
        yield rows,outputs


def sample_plan(folder,split):
    if split in ('train','valid'):
        return read(folder/'history'/(split+'.json'))
    if split=='test':
        return read(folder/'history/timeline.json')
    raise ValueError('Separate cohort required')


if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('folder',type=Path)
    parser.add_argument('split',choices=('train','valid','test'))
    parser.add_argument('--device',choices=('mps','cpu','cuda'),default='cpu')
    args=parser.parse_args()
    records=sample_plan(args.folder,args.split)
    for _ in packets(args.root,records,args.folder/'net1',args.folder/'history/cache',args.device):
        pass

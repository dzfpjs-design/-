"""Offline paired-detector replay at two scales, with and without luminance equalization.

Use verified image bytes only. Do not open labels here. No application or camera writes.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import json
import multiprocessing
from pathlib import Path
from time import perf_counter_ns

import cv2
import numpy as np

from generic_agents.fire_compute import load_detector
from generic_agents.smoke_detector import _decode
from scripts.fire_bench import PRIMARY, SECONDARY
from scripts.fire_sai_source import INDEX, encode, load, require, sha, store
from scripts.fire_sai_replay import photo
from scripts.fire_sai_score import _iou

BASE='dce3a8c632b87127eb7d02e77d8edf678933688f40c8871ae007c32345e5c762'
VIEWS=('original','equalized','tiles','equalized_tiles')
KEEP=8
FLOOR=.01


def plan():
    import onnxruntime as ort
    home=Path(__file__).resolve().parents[1]
    files=[home/'scripts'/f'fire_sai_{m}.py' for m in ('views','score','source','replay')]
    files.extend(home/'src/generic_agents'/name for name in ('fire_compute.py','smoke_detector.py'))
    return encode(dict(sources={p.name:sha(p.read_bytes()) for p in files},models=[PRIMARY,SECONDARY],
                       versions=[np.__version__,cv2.__version__,ort.__version__],
                       baseline=BASE,files=INDEX,views=VIEWS,keep=KEEP,floor=FLOOR,
                       tile_ratio=.6,clahe=dict(channel='YCrCb.Y',grid=[8,8],clip=2.0),
                       policy=dict(ordinary=.5,review=.2,corroborating=.05,overlap=.25,
                                   location=[.1,.5],rank='product',preserve_primary=True)))


def rectangles(width,height):
    w,h=round(.6*width),round(.6*height)
    return [(x,y,w,h) for y in (0,height-h) for x in (0,width-w)]


def improve(bgr):
    ycc=cv2.cvtColor(bgr,cv2.COLOR_BGR2YCrCb)
    ycc[:,:,0]=cv2.createCLAHE(clipLimit=2.,tileGridSize=(8,8)).apply(ycc[:,:,0])
    return cv2.cvtColor(ycc,cv2.COLOR_YCrCb2BGR)


def keep(rows):
    ranked=[]
    for score,box in sorted(rows,key=lambda v:(-v[0],v[1])):
        if all(_iou(prev,box)<=.5 for _,prev in ranked):
            ranked.append([score,box])
        if len(ranked)==KEEP:
            break
    return ranked


def project(raw,size,rect,shape):
    """Undo centered letterboxing, then shift the crop into the full image."""
    x,y,w,h=rect
    height,width=shape[:2]
    require(0<=x<x+w<=width and 0<=y<y+h<=height,'Invalid window')
    scale=size/max(w,h)
    rw,rh=round(w*scale),round(h*scale)
    left,top=(size-rw)//2,(size-rh)//2
    require(raw.ndim==3 and raw.shape[:2]==(1,5) and raw.shape[-1] and np.isfinite(raw).all()
            and 0<=raw[0,4].min() and raw[0,4].max()<=1,'Invalid detector output')
    rows=[]
    for cx,cy,dw,dh,q in raw[0].T[raw[0,4]>=FLOOR].tolist():
        l=max(0,(cx-dw/2-left)/rw)
        t=max(0,(cy-dh/2-top)/rh)
        r=min(1,(cx+dw/2-left)/rw)
        b=min(1,(cy+dh/2-top)/rh)
        if l<r and t<b:
            rows.append([q,[(x+l*w)/width,(y+t*h)/height,(x+r*w)/width,(y+b*h)/height]])
    return keep(rows)


def detect(detector,img,rect):
    x,y,w,h=rect
    scale=detector.size/max(w,h)
    rw,rh=round(w*scale),round(h*scale)
    left,top=(detector.size-rw)//2,(detector.size-rh)//2
    canvas=np.full((detector.size,detector.size,3),114,np.uint8)
    canvas[top:top+rh,left:left+rw]=cv2.resize(img[y:y+h,x:x+w],(rw,rh))
    tensor=np.ascontiguousarray(canvas[:,:,::-1].transpose(2,0,1)[None],dtype=np.float32)
    tensor/=255
    out=detector.model.run(None,{detector.name:tensor})[0]
    return project(out,detector.size,rect,img.shape)


def agree(a,b):
    """Same-view, same-location corroboration. Rank independently of annotation overlap."""
    pairs=[]
    for pa,ba in a:
        for pb,bb in b:
            if min(pa,pb)>=.05 and max(pa,pb)>=.2 and _iou(ba,bb)>=.25:
                pairs.append([pa*pb,ba if pa>=pb else bb])
    return keep(pairs)


def analyze(models,image):
    h,w=image.shape[:2]
    result={}
    us={}
    enhanced=None
    for view in VIEWS:
        begin=perf_counter_ns()
        if view=='equalized':
            enhanced=improve(image)
        img=enhanced if view.startswith('equalized') else image
        boxes=rectangles(w,h) if view.endswith('tiles') else [(0,0,w,h)]
        result[view]=[keep(item for rect in boxes for item in detect(d,img,rect)) for d in models]
        us[view]=(perf_counter_ns()-begin)//1000
    return dict(views=result,us=us)


def _setup():
    global models
    pair=load_detector('cpu')
    models=(pair.primary,pair.secondary)
    require([m.digest for m in models]==[PRIMARY,SECONDARY],'Unrecognized weights')


def _one(job):
    root,out,item,pin=job
    img=_decode(photo(root,item))
    result=analyze(models,img)
    packet=dict(pin=pin,sha=item['sha'],pixels=sha(encode(img.shape)+img.tobytes()),**result)
    store(out/'parts'/(item['sha']+'.json'),encode(dict(body=packet,digest=sha(encode(packet)))))
    return item['sha']


def read_part(root,out,item,pin):
    row=json.loads((out/'parts'/(item['sha']+'.json')).read_bytes())
    body=row['body']
    require(body['sha']==item['sha'] and body['pin']==pin and row['digest']==sha(encode(body))
            and set(body['views'])==set(VIEWS),'Checkpoint mismatch')
    photo(root,item)
    return body


def run(root,out,workers):
    batch=load(root)
    policy=plan()
    pin=sha(policy)
    store(out/'protocol.json',policy)
    print('protocol',pin,flush=True)
    waiting=[]
    for item in batch:
        if (out/'parts'/(item['sha']+'.json')).exists():
            read_part(root,out,item,pin)
        else:
            waiting.append(item)
    if waiting:
        with ProcessPoolExecutor(workers,mp_context=multiprocessing.get_context('spawn'),
                                 initializer=_setup) as pool:
            for i,_ in enumerate(pool.map(_one,[(root,out,item,pin) for item in waiting]),1):
                if i%5==0 or i==len(waiting):
                    store(out/'progress.json',encode(dict(total=len(batch),remaining=len(waiting)-i)),mutable=True)
    require(policy==plan(),'Protocol changed')
    rows=[read_part(root,out,item,pin) for item in batch]
    body=encode(dict(pin=pin,rows=rows))
    store(out/'views.json',body)
    print('sealed',len(rows),sha(body))


if __name__=='__main__':
    cli=argparse.ArgumentParser()
    cli.add_argument('root',type=Path)
    cli.add_argument('out',type=Path)
    cli.add_argument('--workers',type=int,choices=range(1,11),default=4)
    args=cli.parse_args()
    run(args.root,args.out,args.workers)

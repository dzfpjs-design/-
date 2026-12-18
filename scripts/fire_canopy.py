"""Offline comparison of two smoke detectors. No labels or connections to a workspace."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache
import os
from pathlib import Path
from time import perf_counter

import cv2
import numpy as np
import onnxruntime as ort

from scripts import fire_motion_frames as clips, fire_sensitive as images
from scripts.fire_onset import fingerprint, read, require, serialize


HOME = '烟羽背景对照'
MODELS = {
    'raccoon': ('yolo11s_rapid-raccoon_v8.1.0', 'ca8bc8e730387e131f8ff246f4ed2985831f4ce5',
                '613db7510865c48b3c1a9a4f6f2307a2822810490b121e5bb103ea8f1bf1f10b'),
    'quokka': ('yolo11s_quick-quokka_v8.0.0', 'b30f26b77ef727a8ee58bbc8e4bbd175947914fa',
               '753d5c88f9983567d381f85bf35911720d5384fe876867982a43587e4a7bf764'),
}
EVENTS = ('timeline','fresh','extra')
CONTROL = ('clear','watch',*clips.shift.PARTS,'reserved')
DEVELOP = ('train','valid','ridge')
BLOCK = 16


def choose(raw):
    require(raw.shape==(1,5,21504) and np.isfinite(raw).all()
            and np.all((raw[0,4]>=0)&(raw[0,4]<=1)), 'Invalid smoke output')
    valid = np.flatnonzero(raw[0,4]>=.001)
    valid = valid[np.argsort(-raw[0,4,valid],kind='stable')]
    selected = []
    for x,y,w,h,p in raw[0].T[valid].tolist():
        x0,y0,x1,y1 = max(0,x-w/2),max(0,y-h/2),min(1024,x+w/2),min(1024,y+h/2)
        if x1<=x0 or y1<=y0:
            continue
        region = [x0/1024,y0/1024,x1/1024,y1/1024]
        if all(overlap(region,box)<=.5 for _,box in selected):
            selected.append([p,region])
            if len(selected)==8:
                break
    return selected


def overlap(a,b):
    x,y,u,v=a
    i,j,k,l=b
    common=max(0,min(u,k)-max(x,i))*max(0,min(v,l)-max(y,j))
    return common/((u-x)*(v-y)+(k-i)*(l-j)-common)


@lru_cache(maxsize=1)
def load(folder,name):
    cv2.setNumThreads(1)
    file,_,sha=MODELS[name]
    cfg=ort.SessionOptions()
    cfg.intra_op_num_threads=cfg.inter_op_num_threads=1
    cfg.add_session_config_entry('session.intra_op.allow_spinning','0')
    model=ort.InferenceSession(clips.maps.checked(folder/(file+'.onnx'),sha),sess_options=cfg,
                               providers=['CPUExecutionProvider'])
    x,=model.get_inputs()
    y,=model.get_outputs()
    tags=model.get_modelmeta().custom_metadata_map
    require(x.name=='images' and x.type=='tensor(float)' and x.shape[1]==3 and y.shape[1]==5
            and tags['names']=="{0: 'item'}" and tags['task']=='detect' and tags['imgsz']=='[1024, 1024]',
            'Unexpected detector signature')
    return model


def detect(model,image):
    rgb=cv2.resize(image,(1024,1024),interpolation=cv2.INTER_LINEAR)[:,:,::-1]
    batch=np.ascontiguousarray(rgb.transpose(2,0,1)[None],dtype=np.float32)
    batch/=255
    return choose(model.run(None,{'images':batch})[0])


def check(rows,source):
    for r,s in zip(rows,source,strict=True):
        require(r['key']==s['digest'] and 0<r['ms']<600000 and len(r['boxes'])<=8,'Wrong image or runtime')
        previous=1
        for p,(x,y,u,v) in r['boxes']:
            require(.001<=p<=previous and 0<=x<u<=1 and 0<=y<v<=1,'Invalid prediction')
            previous=p


def batch(args):
    folder,models,name,file,pin,source=args
    if not file.exists():
        model=load(models,name)
        rows=[]
        for r in source:
            image=images.image(folder,r)
            start=perf_counter()
            boxes=detect(model,image)
            rows.append(dict(key=r['digest'],boxes=boxes,ms=round((perf_counter()-start)*1000,3)))
        check(rows,source)
        clips.maps.seal(file,dict(plan=pin,rows=rows))
    blob=file.read_bytes()
    data=read(file,fingerprint(blob))
    require(data['plan']==pin,'Changed prediction protocol')
    check(data['rows'],source)
    return fingerprint(blob)


def specification(name,part,source):
    return dict(model=MODELS[name],part=part,source=fingerprint(serialize(source)),size=len(source),
                cv=cv2.__version__,runtime=ort.__version__,numpy=np.__version__,block=BLOCK,
                files=[clips.source.file_sha(Path(p)) for p in (__file__,images.__file__,clips.__file__)])


def run(pool,root,models,name,part):
    folder,source=clips.dataset(root,part)
    dest=root/HOME/name/part
    pin=clips.maps.seal(dest/'plan.json',specification(name,part,source))
    jobs=[(folder,models,name,dest/f'{i//BLOCK:04d}.json',pin,source[i:i+BLOCK])
          for i in range(0,len(source),BLOCK)]
    start=perf_counter()
    hashes=[]
    for sha in pool.map(batch,jobs):
        hashes.append(sha)
        if len(hashes)%32==0:
            print(name,part,len(hashes),len(jobs),round(perf_counter()-start),flush=True)
    print(name,part,len(source),clips.maps.seal(dest/'index.json',dict(plan=pin,blocks=hashes)),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('root',type=Path)
    parser.add_argument('models',type=Path)
    parser.add_argument('name',choices=MODELS)
    parser.add_argument('parts',nargs='+',choices=EVENTS+DEVELOP+CONTROL)
    parser.add_argument('--workers',type=int,default=12)
    args=parser.parse_args()
    os.umask(0o077)
    with ProcessPoolExecutor(args.workers) as workers:
        for part in args.parts:
            run(workers,args.root.resolve(),args.models.resolve(),args.name,part)

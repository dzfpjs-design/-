"""Chronological retrospective replay. A proposal can add a review, never suppress a signal."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
import os
import sys

import cv2
import numpy as np

from scripts import fire_lens_detect as detect, fire_rise_predict as scan
from scripts.fire_onset import lock, require, fingerprint, serialize
from scripts.fire_onset_rank import iou
from scripts.fire_plume_inputs import file_sha, partition

UNSEEN='29e0769c22a2870679902bf5e50263b0df5dfff9655abd30398265119c50389b'
PARTS=('timeline','fresh','extra','unseen','clear','watch')
THRESHOLD=.1


def init():
    if os.environ.get('ONNX_DEPS'):
        sys.path.append(os.environ['ONNX_DEPS'])
    detect.init()


def choose(main, detail, cutoff):
    if not main or not detail or min(main[-1],detail[-1]) < cutoff:
        return None
    for box in (main,detail):
        if not (len(box)==5 and np.isfinite(box).all() and 0<=box[0]<box[2]<=1 and
                0<=box[1]<box[3]<=1 and 0<=box[4]<=1):
            raise ValueError('Invalid proposal')
    return detail[:4] if iou(main[:4],detail[:4])>=.25 else None


def contrast(median, box):
    """Compare the median historical change within a candidate and its surrounding band."""
    h,w=median.shape
    x,y,r,b=box
    def interval(l,u,n):
        start,end=int(l*n),int(np.ceil(u*n))
        return max(0,start), min(n,end)
    a,c=interval(x,r,w)
    t,d=interval(y,b,h)
    dx,dy=max(4,c-a),max(4,d-t)
    l,u=max(0,a-dx),max(0,t-dy)
    m=np.ones_like(median[u:min(d+dy,h),l:min(c+dx,w)],dtype=bool)
    m[t-u:d-u,a-l:c-l]=False
    around=median[u:u+m.shape[0],l:l+m.shape[1]][m]
    inside=median[t:d,a:c]
    if inside.size<9 or around.size<8:
        return None
    bg=float(np.median(around))
    spread=max(5.,float(np.median(abs(around.astype(np.float32)-bg)))*1.4826)
    return (float(np.median(inside))-bg)/spread


def worker(job):
    from generic_agents.smoke_detector import _decode
    folder,sequence,start,target,recipe=job
    signature=fingerprint(serialize([recipe,scan.data.identity(sequence),start]))
    if target.exists():
        rows=scan.read_packet(target,signature)
        require([r['key'] for r in rows]==[r['digest'] for r in sequence[start:]],'Checkpoint order changed')
        return rows
    batch=[]
    for i,(meta,frame) in enumerate(scan.data.encoded(sequence,folder,start),start):
        out=dict(**meta,coarse=None,fine=None,change=None)
        if frame is not None:
            change=np.sort(frame[:,:,3:6],axis=2)[:,:,1]
            blob=(folder/sequence[i]['file']).read_bytes()
            require(fingerprint(blob)==meta['key'],'Image changed')
            image=detect.enhance(_decode(blob),change)
            primary=detect.infer(image,detect.pair.primary,1280,True)
            if len(primary):
                out['coarse']=primary[primary[:,4].argmax()].tolist()
            if out['coarse'] and out['coarse'][-1]>=THRESHOLD:
                detail=detect.infer(image,detect.pair.secondary,2048,False)
                if len(detail):
                    out['fine']=detail[detail[:,4].argmax()].tolist()
                matched=choose(out['coarse'],out['fine'],THRESHOLD)
                if matched:
                    out['change']=contrast(change,matched)
        batch.append(out)
    require([r['key'] for r in batch]==[r['digest'] for r in sequence[start:]],'Missing frame')
    scan.seal(target,signature,batch)
    return batch


def policy(item):
    broad=choose(item['coarse'],item['fine'],THRESHOLD)
    tight=choose(item['coarse'],item['fine'],.5)
    visible=broad if item['change'] is not None and item['change']>=3 else None
    return dict(paired=broad, strict=tight, contrast=visible)


def specification(frames):
    return dict(frames=scan.data.identity(frames),models=[detect.PRIMARY,detect.SECONDARY],
                code=[file_sha(Path(q)) for q in (__file__,detect.__file__,scan.data.__file__,scan.__file__)],
                cv=cv2.__version__,numpy=np.__version__)


def evaluate(root,dir_,part,pool):
    src,frames=scan.frames(root,part,UNSEEN)
    require(src.resolve().is_relative_to(root) and all((src/f['file']).resolve().is_relative_to(src.resolve())
            and file_sha(src/f['file'])==f['digest'] for f in frames),'Archive changed')
    dest=dir_/part
    dest.mkdir(mode=0o700,parents=True,exist_ok=True)
    plan=specification(frames)
    lock(dest/'plan.json',plan)
    recipe=fingerprint(serialize(plan))
    tasks=[]
    for seq in partition(frames):
        for batch,start in scan.split(seq,n=14):
            tasks.append((src,batch,start,dest/(batch[start]['digest']+'.json'),recipe))
    output={}
    for n,rows in enumerate(pool.map(worker,tasks),1):
        output.update({v['key']:v for v in rows})
        if n%10==0:
            print(part,n,len(tasks),len(output),flush=True)
    require(len(output)==len(frames),'Incomplete replay')
    ordered=[output[f['digest']] for f in frames]
    scan.seal(dest/'observed.json',recipe,ordered)
    print(part,len(ordered),file_sha(dest/'observed.json'),flush=True)


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('root',type=Path)
    p.add_argument('dest',type=Path)
    p.add_argument('parts',nargs='+',choices=PARTS)
    p.add_argument('--workers',type=int,default=8)
    a=p.parse_args()
    with ProcessPoolExecutor(a.workers,initializer=init) as pool:
        for part in a.parts:
            evaluate(a.root.resolve(),a.dest,part,pool)

"""Reconstruct causal clips and isolate competing motion peaks, without annotation inputs."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
import json
import math
import os
from pathlib import Path

import cv2
import numpy as np
import torch

from scripts import fire_motion_frames as clips, fire_motion_replay as replay, fire_motion_train as fit
from scripts.fire_onset import read, require, fingerprint, serialize

HOME = '局部烟羽复核'
DEV = ('train','valid','ridge')
PARTS = (*DEV,*replay.PARTS)
EDGE = 112
COUNT = 3
STEP = 36
NORM = np.array([clips.W,clips.H,clips.W,clips.H], dtype=np.float32)


def compete(plane):
    """Three peaks at least 48 pixels apart, with the other peaks as a clutter reference."""
    data = np.asarray(plane)
    require(data.shape == (5, clips.H//4, clips.W//4) and np.isfinite(data).all(), 'Bad heat map')
    score = data[0].copy()
    h,w = score.shape
    y,x = np.mgrid[:h,:w]
    distinct = []
    for _ in range(COUNT+1):
        i,j = divmod(int(score.argmax()), w)
        logit,dx,dy,lw,lh = data[:,i,j].tolist()
        width,height = [fit.net.head.ANCHOR*math.exp(min(4,max(-3,t))) for t in (lw,lh)]
        cx,cy = j+.5+dx*width,i+.5+dy*height
        box = [max(0.,(cx-width*.5)/w),max(0.,(cy-height*.5)/h),
               min(1.,(cx+width*.5)/w),min(1.,(cy+height*.5)/h)]
        if not (box[0]<box[2] and box[1]<box[3]):
            # Secondary low-confidence regressions may land wholly outside.
            box = [j/w,i/h,(j+1)/w,(i+1)/h]
        distinct.append(dict(score=logit,box=box,cell=[j,i]))
        score[(x-j)**2+(y-i)**2 < 12**2] = -np.inf
    for i,entry in enumerate(distinct[:COUNT]):
        entry['margin'] = entry['score'] - distinct[1 if i==0 else 0]['score']
        entry['contrast'] = entry['score'] - distinct[-1]['score']
        entry['crowd'] = int((data[0] >= entry['score']-0.75).sum())
    return distinct[:COUNT]


def crop(image, raw):
    """Geometric mapping is retained for converting the new boundaries to the original grid."""
    x,y,u,v = np.asarray(raw)*NORM
    side = int(np.clip(round(3.2*max(u-x,v-y)), 80, 320))
    left = int(np.clip(round((x+u-side)/2),0,clips.W-side))
    top = int(np.clip(round((y+v-side)/2),0,clips.H-side))
    view = cv2.resize(image[top:top+side,left:left+side], (EDGE,EDGE), interpolation=cv2.INTER_LINEAR)
    return view, [left,top,side]


def recipe(root, part, device):
    base = root/clips.HOME
    sha = clips.source.file_sha
    read(base/'fit/selected.json',replay.SELECTED)
    return dict(part=part,device=device,torch=str(torch.__version__),cv=cv2.__version__,
                selected=replay.SELECTED,code=[sha(Path(f)) for f in
                    (__file__,fit.net.__file__,fit.net.head.__file__,clips.__file__)],
                inputs=sha(base/part/'index.json'),shape=[COUNT,EDGE,EDGE,clips.C])


def dataset(root, part):
    require(part in PARTS,'Unknown partition')
    src, rows = clips.dataset(root,part)
    reference, index = clips.read(root,part)
    require(reference==rows,'Source changed')
    by_key = {row['digest']:row for row in rows}
    @lru_cache(maxsize=104)
    def frame(key):
        return clips.source.image(src,by_key[key])
    def reconstruct(entry):
        batch = [frame(key) for key in (*entry['refs'],entry['key'])]
        if not entry['refs']:
            require(entry['state']=='history','Missing history flag')
            return None
        array = clips.encode(batch)
        if array is None:
            require(entry['state']=='unstable','Registration outcome changed')
        else:
            require(entry['state']=='ok' and clips.maps.digest(array.tobytes())==entry['sha'],
                    'Reconstructed pixels do not match registered inputs')
        return array
    return rows,index,reconstruct


def decode(path,row):
    raw = clips.maps.checked(path/'patches'/row['key'],row['sha'])
    return np.frombuffer(raw,np.uint8).reshape(COUNT,EDGE,EDGE,clips.C)


def check(path,batch,results):
    for item,row in zip(batch,results,strict=True):
        require(row['key']==item['key'] and row['state']==item['state'],'Exposure order')
        require(len(row['peaks']) == (COUNT if item['state']=='ok' else 0),'Missing peaks')
        if row['peaks']:
            decode(path,row)


@torch.inference_mode()
def generate(path,batch,images,model,device):
    valid = [i for i,arr in enumerate(images) if arr is not None]
    output = [dict(key=row['key'],state=row['state'],peaks=[]) for row in batch]
    for start in range(0,len(valid),6):
        indexes = valid[start:start+6]
        tensor = fit.net.tensor(np.stack([images[i] for i in indexes]),device)
        planes = model(tensor).cpu().numpy()
        for i,plane in zip(indexes,planes,strict=True):
            peaks = compete(plane)
            patches = []
            for peak in peaks:
                patch,peak['crop'] = crop(images[i],peak['box'])
                patches.append(patch)
            sha = clips.maps.store(path/'patches'/batch[i]['key'],np.stack(patches).tobytes())
            output[i].update(peaks=peaks,sha=sha)
    return output


def prepare(root,part,model,device,pool):
    path = root/HOME/part
    plan = clips.maps.seal(path/'plan.json',recipe(root,part,device))
    _,index,worker = dataset(root,part)
    output = []
    for start in range(0,len(index),STEP):
        batch = index[start:start+STEP]
        marker = path/'resume'/f'{start:05}.json'
        if marker.exists():
            saved = json.loads(marker.read_bytes())
            require(saved['plan']==plan,'Stale batch')
            results = saved['rows']
            check(path,batch,results)
        else:
            results = generate(path,batch,list(pool.map(worker,batch)),model,device)
            clips.maps.seal(marker, dict(plan=plan,rows=results))
        output.extend(results)
        if start%(STEP*8)==0:
            print(part,len(output),len(index),flush=True)
    return clips.maps.seal(path/'index.json',dict(plan=plan,rows=output))


def cached(root,part):
    path = root/HOME/part
    data = json.loads((path/'index.json').read_bytes())
    spec = read(path/'plan.json',data['plan'])
    require(recipe(root,part,spec['device'])==spec,'Method or inputs changed')
    frames,entries = clips.read(root,part)
    for f,r in zip(entries,data['rows'],strict=True):
        require(f['key']==r['key'] and f['state']==r['state'],'Wrong input identity')
        require(len(r['peaks'])==(COUNT if r['state']=='ok' else 0),'Wrong peak count')
    return frames,data['rows']


def main(root,device,parts):
    clips.init()
    torch.set_num_threads(2)
    model,_ = fit.load(root,device)
    with ThreadPoolExecutor(7) as pool:
        for part in parts:
            print('sealed',part,prepare(root,part,model,device,pool),flush=True)


if __name__=='__main__':
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('root',type=Path)
    cli.add_argument('parts',nargs='+',choices=[*PARTS,'eval'])
    cli.add_argument('--device',choices=('mps','cpu'),default='mps')
    args = cli.parse_args()
    main(args.root.resolve(),args.device,replay.PARTS if args.parts==['eval'] else args.parts)

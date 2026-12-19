"""Build contextual candidate patches using only the current and previous camera originals."""
import argparse
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
from pathlib import Path
import time

import cv2
import numpy as np

from scripts.fire_bench import checksum
from scripts.fire_codec_views import groups
from scripts.fire_feature_maps import checked, seal, store
from scripts.fire_fine_data import align
from scripts.fire_prior_cues import require
from scripts.fire_ridge_proposals import datasets, read

SIDE = 36
MAX = 80
TRAIN_AUG = 8
LAGS = ((60,30,150),(300,180,420))


def intersection(boxes, candidates):
    a = np.maximum(boxes[:,None,:2],candidates[None,:,:2])
    b = np.minimum(boxes[:,None,2:4],candidates[None,:,2:4])
    both = np.maximum(b-a,0).prod(axis=2)
    left = (boxes[:,2:4]-boxes[:,:2]).prod(axis=1)
    right = (candidates[:,2:4]-candidates[:,:2]).prod(axis=1)
    return both/np.maximum(1.e-10,left[:,None]+right[None,:]-both)


def pick(proposals):
    """Give each model equal opportunity, including a range of weak small boxes."""
    result = []
    for bank in proposals:
        size = bank[:,2:4]-bank[:,:2]
        keep = (size.min(axis=1)>=.002) & (size.prod(axis=1)<.15) & (bank[:,4]>0)
        filtered = bank[keep]
        if not len(filtered):
            continue
        rects = np.column_stack((filtered[:,:2],size[keep]))
        indices = cv2.dnn.NMSBoxes((rects*4096).tolist(), filtered[:,4].tolist(), 0., .54)
        result.extend(filtered[i,:4] for i in indices[:MAX//2])
    return np.array(result, dtype=np.float32).reshape(-1,4)


def augment(box,seed):
    """Training only. Generate plausible proposals even on a missed plume."""
    rng = np.random.default_rng(seed)
    gt = np.asarray(box,dtype=np.float32)
    size = gt[2:]-gt[:2]
    wh = size*np.exp(rng.uniform(-.52,.52,(TRAIN_AUG,2)))
    mid = (gt[:2]+gt[2:])/2 + size*rng.uniform(-.22,.22,(TRAIN_AUG,2))
    return np.column_stack((mid-wh/2,mid+wh/2)).clip(0,1).astype(np.float32)


def response(boxes,bank):
    return np.stack([(intersection(boxes,model)*model[None,:,4]).max(axis=1)
                     for model in bank],axis=1)


def points(boxes,w,h):
    center = ((boxes[:,:2]+boxes[:,2:4])*.5)*[w,h]
    scale = np.maximum((boxes[:,2:4]-boxes[:,:2])*[w,h],8)
    # Include sky and ground even for a flat plume, compress extreme aspect ratios.
    span = np.maximum(scale,scale[:,::-1]*.68)*3
    grid = ((np.arange(SIDE)+.5)/SIDE-.5)
    x = center[:,0,None]+span[:,0,None]*grid-.5
    y = center[:,1,None]+span[:,1,None]*grid-.5
    return np.repeat(x.astype(np.float32),SIDE,axis=0), np.tile(y.reshape(-1,1).astype(np.float32),(1,SIDE))


def patches(image,x,y,dx=0.,dy=0.):
    return cv2.remap(image,x-np.float32(dx),y-np.float32(dy),cv2.INTER_LINEAR,
                     borderMode=cv2.BORDER_REPLICATE).reshape(-1,SIDE,SIDE,3)


def reference(now,history):
    earlier = []
    for target,low,high in LAGS:
        ok = [i for i,(row,*_) in enumerate(history)
              if row['group']==now['group'] and row['watch']!=now['watch']
              and low <= now['stamp']-row['stamp'] <= high]
        if not ok:
            return []
        i = min(ok,key=lambda j:abs(now['stamp']-history[j][0]['stamp']-target))
        earlier.append(history[i])
    return earlier if earlier[0][0]['watch']!=earlier[1][0]['watch'] else []


def observe(current,history,extra):
    row,img,gray,bank = current
    boxes = pick(bank)
    if extra is not None:
        boxes = np.concatenate((boxes,extra))
    if not len(boxes):
        return 0, None
    h,w = img.shape[:2]
    x,y = points(boxes,w,h)
    view = patches(img,x,y)
    crops,other = [],[]
    status = 0
    for _,old,gray_before,prior in reference(row,history):
        if gray.shape!=gray_before.shape:
            break
        shift = align(gray,gray_before)
        if shift is None:
            break
        dx,dy = shift
        crops.append(patches(old,x,y,dx,dy))
        offset = np.float32([dx/w,dy/h,dx/w,dy/h])
        other.append(response(boxes-offset,prior))
    if len(crops)==2:
        status = 1
    else:
        crops = [view,view]
        other = [np.zeros((len(boxes),2),np.float32)]*2
    features = np.column_stack((boxes,response(boxes,bank),*other)).astype(np.float32)
    return status,(features,np.concatenate((view,*crops),axis=3))


def sequence(folder, ids, rows, bank, labels):
    """One channel's history only. Each checkpoint can restart independently."""
    history = deque()
    for i in ids:
        row = rows[i]
        while history and row['stamp']-history[0][0]['stamp'] > LAGS[-1][2]:
            history.popleft()
        require(not history or (row['stamp']>history[-1][0]['stamp'] and row['group']==history[-1][0]['group']))
        raw = checked(folder/(row['digest']+'.watch.jpg'),row['watch'])
        image = cv2.imdecode(np.frombuffer(raw,np.uint8),cv2.IMREAD_COLOR|cv2.IMREAD_IGNORE_ORIENTATION)
        require(image is not None and list(image.shape[1::-1])==row['size'])
        gray = cv2.cvtColor(cv2.resize(image,None,fx=.5,fy=.5,interpolation=cv2.INTER_AREA),cv2.COLOR_BGR2GRAY)
        current = (row,image,gray,bank[i])
        gt = labels[i]['box'] if labels else None
        extra = augment(gt,int(row['digest'][:10],16)) if gt else None
        status, item = observe(current,history,extra)
        history.append(current)
        yield i,status,item


def pack(folder, ids, rows, bank, labels, dest, config):
    where = dest/f'{ids[0]:04}.json'
    if where.is_file():
        old = json.loads(where.read_bytes())
        require(old['policy']==config and old['ids']==ids)
        checked(where.with_suffix('.npz'),old['data'])
        return where.name,checksum(where.read_bytes())
    feats,patch,offset,stable = [],[],[0],[]
    for i,state,item in sequence(folder,ids,rows,bank,labels):
        if item is not None:
            feats.append(item[0])
            patch.append(item[1])
        offset.append(offset[-1]+(len(item[0]) if item is not None else 0))
        stable.append(state)
    stream = BytesIO()
    np.savez(stream, geometry=np.concatenate(feats) if feats else np.empty((0,10),np.float32),
             views=np.concatenate(patch) if patch else np.empty((0,SIDE,SIDE,9),np.uint8))
    pin = store(where.with_suffix('.npz'),stream.getvalue())
    receipt = dict(policy=config,ids=ids,data=pin,offset=offset,stable=stable)
    return where.name,seal(where,receipt)


def prepare(root,encoded,dest,proposals,names,workers):
    from scripts.fire_fine_data import manifest
    cv2.setNumThreads(1)
    datasets_by_name = datasets(root,encoded)
    blocks = json.loads(checked(dest/'raw/index.json',proposals))
    config = seal(dest/'views/config.json',dict(proposals=proposals,side=SIDE,limit=MAX,lags=LAGS,
                  train_aug=TRAIN_AUG,opencv=cv2.__version__,script=checksum(Path(__file__).read_bytes())))
    start = time.monotonic()
    for name in names:
        require(name in datasets_by_name)
        folder,rows = datasets_by_name[name]
        bank = read(dest/'raw',name,rows,blocks[name])
        labels = manifest(root/'烟羽专用训练/history','train') if name=='train' else None
        dest_group = dest/'views'/name
        refs = {}
        with ThreadPoolExecutor(workers) as pool:
            jobs = [pool.submit(pack,folder,ids,rows,bank,labels,dest_group,config) for ids in groups(rows)]
            for i,job in enumerate(jobs):
                file,pin = job.result()
                refs[file] = pin
                if i%8==0:
                    print(name,i+1,len(jobs),round(time.monotonic()-start,1),flush=True)
        print(name,seal(dest_group/'index.json',dict(policy=config,blocks=refs)),flush=True)


if __name__=='__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    for k in ('root','encoded','dest'):
        ap.add_argument(k,type=Path)
    ap.add_argument('proposals')
    ap.add_argument('names',nargs='+',choices=('train','valid','timeline','days'))
    ap.add_argument('--workers',default=4,type=int)
    prepare(**vars(ap.parse_args()))

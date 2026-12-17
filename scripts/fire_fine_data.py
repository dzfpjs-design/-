"""Strictly causal, two-reference crops for distant smoke. Private research only."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json

import cv2
import numpy as np

from scripts.fire_pair_background import checked
from scripts.fire_pair_data import nearest, sha

PINS = {
    'train': '74bd084f815471db1e057b9235868ccd44e5b18f45a4c7ef14d5261bf11404b1',
    'valid': '4c664593ff66e00da711e11404379a02b1a41a70cbed661a6e49a4fe977b5142',
    'timeline': '30151083a82e44134e73cecf99eca1b3d012410faa2de9ffc8d2d4199fa006cc',
    'external.inputs': '08ef481ac00af9bd9002aa3fd2f95cfb281575ac55f9d087dd9f46a8022af763',
}
WIDTH, HEIGHT = 1920, 1200
PATCH = 320


def manifest(folder, key):
    rows = json.loads(checked(folder/(key+'.json'), PINS[key]))
    if len(set(r['digest'] for r in rows)) != len(rows):
        raise ValueError('Repeated input')
    return rows


def decode(root, item):
    path = (root/item['file']).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError('Frame outside corpus')
    raw = path.read_bytes()
    if sha(raw)!=item['digest']:
        raise ValueError('Original changed')
    img = cv2.imdecode(np.frombuffer(raw,np.uint8), cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION)
    if img is None or list(img.shape[1::-1])!=item['size']:
        raise ValueError('Frame geometry')
    return cv2.resize(img,(WIDTH,HEIGHT),interpolation=cv2.INTER_AREA)


def references(items):
    index = {}
    result = {}
    if len({r['group'] for r in items})!=1:
        raise ValueError('Different cameras')
    for r in items:
        now = r['stamp']
        if index and now<=max(index):
            raise ValueError('Clock reversal')
        prior = []
        for dt in (300,600):
            stamp = nearest(index,now-dt,45)
            if stamp is None or index[stamp]['size']!=r['size']:
                break
            if prior and not 255<=prior[-1]-stamp<=345:
                break
            if index[stamp]['digest'] in [r['digest']]+[index[t]['digest'] for t in prior]:
                break
            prior.append(stamp)
        index[now] = r
        result[now] = prior
    return result


def align(current, old):
    """Robust global translation, measured on a half-resolution image; do not extrapolate."""
    if current.shape!=old.shape or current.ndim!=2:
        return None
    pts = cv2.goodFeaturesToTrack(old,260,.012,16)
    if pts is None or len(pts)<16:
        return None
    found,ok,err = cv2.calcOpticalFlowPyrLK(old,current,pts,None,winSize=(21,21),maxLevel=3)
    if found is None:
        return None
    keep = ((ok[:,0]>0)&(err[:,0]<22))
    if keep.sum()<max(12,len(pts)*.38):
        return None
    delta = (found-pts)[keep,0]
    shift = np.median(delta,axis=0)
    inliers = np.linalg.norm(delta-shift,axis=1)<1.55
    if inliers.mean()<.68 or np.max(np.abs(shift))>13:
        return None
    support = pts[keep,0][inliers]
    if np.ptp(support[:,0])<current.shape[1]*.25:
        return None
    return np.median(delta[inliers],axis=0)*2


def stack(now, earlier, gray):
    if len(earlier)!=2:
        return 'history',None
    current = now[1]
    aligned = []
    for stamp, image in earlier:
        shift = align(gray[now[0]],gray[stamp])
        if shift is None:
            return 'unstable',None
        matrix = np.float32([[1,0,shift[0]],[0,1,shift[1]]])
        old = cv2.warpAffine(image,matrix,(WIDTH,HEIGHT),dst=current.copy(),
                             flags=cv2.INTER_LINEAR,borderMode=cv2.BORDER_TRANSPARENT)
        # Estimate a broad exposure drift, without labeling local motion as smoke.
        size = (24,15)
        avg = cv2.resize(current,size,interpolation=cv2.INTER_AREA).astype(np.int16)
        offset = avg - cv2.resize(old,size,interpolation=cv2.INTER_AREA)
        correction = cv2.resize(np.clip(offset,-26,26),(WIDTH,HEIGHT),interpolation=cv2.INTER_LINEAR)
        aligned.append(cv2.add(old,correction,dtype=cv2.CV_8U))
    return 'ready',np.concatenate([current,*aligned],axis=2)


def load_group(root, items):
    rows = sorted(items,key=lambda x:x['stamp'])
    histories = references(rows)
    images = {r['stamp']:decode(root,r) for r in rows}
    gray = {k:cv2.resize(cv2.cvtColor(v,cv2.COLOR_BGR2GRAY),(WIDTH//2,HEIGHT//2),
                         interpolation=cv2.INTER_AREA) for k,v in images.items()}
    out = []
    for r in rows:
        if not r.get('target',True):
            continue
        stamp = r['stamp']
        previous = histories[stamp]
        state,array = stack((stamp,images[stamp]),[(t,images[t]) for t in previous],gray)
        out.append((r,previous,state,array))
    return out


def load(root, rows):
    groups = defaultdict(list)
    for r in rows:
        groups[r['group']].append(r)
    with ThreadPoolExecutor(5) as pool:
        return [entry for batch in pool.map(lambda g:load_group(root,g),groups.values()) for entry in batch]


def patch(frame, box, rng, side, point=None):
    """One real crop, all three frames sharing exactly the same crop and orientation."""
    target = np.zeros(5,np.float32)
    x = rng.integers(0,WIDTH-side+1)
    y = rng.integers(0,HEIGHT-side+1)
    flip = rng.random()<.5
    if box is not None:
        l,t,r,b=np.array(box)*[WIDTH,HEIGHT,WIDTH,HEIGHT]
        point = (l+r)/2,(t+b)/2
    if point is not None:
        cx,cy = point
        x = int(np.clip(cx-rng.uniform(.15,.85)*side,0,WIDTH-side))
        y = int(np.clip(cy-rng.uniform(.15,.85)*side,0,HEIGHT-side))
    if box is not None:
        dx = (cx-x)/side
        target[:] = [1.,1.-dx if flip else dx,(cy-y)/side,(r-l)/side,(b-t)/side]
    img = frame[y:y+side,x:x+side]
    if flip:
        img = img[:,::-1]
    return cv2.resize(img,(PATCH,PATCH),interpolation=cv2.INTER_LINEAR),target


def difficult(frame):
    """Sample negatives around the largest local joint change, not only random sky."""
    a,b,c=np.split(cv2.resize(frame,(240,150),interpolation=cv2.INTER_LINEAR),3,axis=-1)
    diff=np.minimum(cv2.absdiff(a,b),cv2.absdiff(a,c)).mean(axis=2).astype(np.float32)
    score=cv2.blur(np.minimum(diff,50.),(5,5))
    score[:3]=score[-3:]=0
    score[:,:3]=score[:,-3:]=0
    out=[]
    for _ in range(5):
        y,x=np.unravel_index(int(np.argmax(score)),score.shape)
        out.append((int(x)*8+4,int(y)*8+4))
        score[max(y-16,0):y+16,max(x-16,0):x+16]=0
    return out

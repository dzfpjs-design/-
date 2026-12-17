"""Causal per-pixel history for fixed-view smoke, independent of any proposal boxes."""
import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import hashlib
from pathlib import Path

import cv2
import numpy as np

from scripts.fire_fine_data import manifest
from scripts.fire_onset import lock, read, require


W, H, C = 1024, 672, 12
HISTORY = ((60, 90), (240, 90), (720, 180))
VERSION = 1


def raw_sha(data):
    return hashlib.sha256(data).hexdigest()


def file_sha(path):
    with path.open('rb') as handle:
        return hashlib.file_digest(handle, 'sha256').hexdigest()


def partition(rows):
    """Reject repeated bytes, unsorted clocks and mixed sensors."""
    seen, groups = set(), defaultdict(list)
    for r in rows:
        key, group = r['digest'], r['group']
        require(key not in seen, 'Duplicate source image')
        seq = groups[group]
        require(not seq or r['stamp'] > seq[-1]['stamp'], 'Invalid camera order')
        seen.add(key)
        seq.append(r)
    return list(groups.values())


def prior(seq, offset):
    now = seq[offset]
    stamps, used = [], {now['digest']}
    for lag, tolerance in HISTORY:
        eligible = [(abs(now['stamp']-lag-i['stamp']), j) for j,i in enumerate(seq[:offset])
                    if now['group']==i['group'] and now['size']==i['size'] and
                    i['digest'] not in used and i['stamp']<now['stamp'] and
                    abs(now['stamp']-lag-i['stamp'])<=tolerance]
        if not eligible:
            return None
        _,index = min(eligible)
        used.add(seq[index]['digest'])
        stamps.append(index)
    if not stamps[0] > stamps[1] > stamps[2]:
        return None
    return stamps


def image(source, row):
    name = (source/row['file']).resolve()
    require(name.is_relative_to(source.resolve()), 'Invalid image path')
    raw = name.read_bytes()
    require(raw_sha(raw)==row['digest'], 'Changed image')
    color = cv2.imdecode(np.frombuffer(raw,np.uint8),
                         cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION)
    require(color is not None and list(color.shape[1::-1])==row['size'], 'Invalid geometry')
    bgr = cv2.resize(color,(W,H),interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(bgr,cv2.COLOR_BGR2GRAY)
    return bgr, gray


def translate(old, current):
    # Subpixel translation on static corners. No interpolation between cameras
    # or artificial zero residual when the view has moved.
    pts = cv2.goodFeaturesToTrack(current,320,.005,14)
    if pts is None or len(pts)<15:
        return None
    dst,ok,err = cv2.calcOpticalFlowPyrLK(current,old,pts,None,winSize=(17,17),maxLevel=2)
    if dst is None:
        return None
    keep = (ok[:,0]>0)&(err[:,0]<25)
    if keep.sum()<max(14,len(pts)*.26):
        return None
    flow = (pts-dst)[keep,0]
    center = np.median(flow,axis=0)
    valid = np.linalg.norm(flow-center,axis=1)<1.25
    if valid.sum()<max(12,len(flow)*.55) or np.max(np.abs(center))>12:
        return None
    support = pts[keep,0][valid]
    if np.ptp(support[:,0])<W*.22:
        return None
    return np.median(flow[valid],axis=0)


def blur(x, side):
    return cv2.blur(x,(side,side))


def align(entry, old):
    bgr, gray = entry
    dx = translate(old[1],gray)
    if dx is None:
        return None
    base = cv2.warpAffine(old[0],np.float32([[1,0,dx[0]],[0,1,dx[1]]]),(W,H),
                          flags=cv2.INTER_LINEAR, dst=bgr.copy(),borderMode=cv2.BORDER_TRANSPARENT)
    delta = cv2.subtract(bgr,base,dtype=cv2.CV_32F)
    # Estimate illumination drift over a much larger patch than the plume.
    offset = cv2.resize(delta,(16,11),interpolation=cv2.INTER_AREA)
    offset = cv2.GaussianBlur(offset,(3,3),0)
    delta -= cv2.resize(np.clip(offset,-28,28),(W,H),interpolation=cv2.INTER_LINEAR)
    return delta, cv2.cvtColor(base,cv2.COLOR_BGR2GRAY)


def features(entry, refs):
    require(len(refs)==3, 'Missing history')
    aligned = []
    for before in refs:
        pair = align(entry,before)
        if pair is None:
            return None
        aligned.append(pair)
    color, gray = entry
    near, mid, far = [cv2.cvtColor(i[0],cv2.COLOR_BGR2GRAY) for i in aligned]
    recent = blur(near,5)
    long = blur(far,5)
    # Use changes before the current image to estimate unstable backgrounds.
    noise = np.sqrt(blur(np.square(blur(mid-near,5)),15))
    signal = np.clip(recent/(1.4+noise),-6,6)
    def texture(g):
        return blur(cv2.absdiff(g,blur(g,5)).astype(np.float32),9)
    drop = texture(aligned[-1][1])-texture(gray)
    out = np.empty((H,W,C),np.uint8)
    out[:,:,:3] = color
    out[:,:,3:6] = np.clip(128+aligned[-1][0]*4,0,255)
    for j,(f,s) in enumerate(((near,5),(mid,4),(signal,19),(long,6),(drop,12),(noise,6))):
        out[:,:,6+j] = np.clip(128+f*s,0,255)
    return out


def cache_group(source, folder, seq):
    gid = raw_sha(seq[0]['group'].encode())[:20]
    directory = folder/gid
    directory.mkdir(mode=0o700,parents=True,exist_ok=True)
    index = directory/'index.json'
    if index.exists():
        entries = read(index)
        require([i['key'] for i in entries]==[r['digest'] for r in seq], 'Group changed')
        for item in entries:
            if item.get('file'):
                require(file_sha(folder/item['file'])==item['sha'], 'Changed feature data')
        return entries
    images = {}
    results = []
    for n, row in enumerate(seq):
        images[n] = image(source,row)
        links = prior(seq,n)
        item = dict(key=row['digest'], group=row['group'], stamp=row['stamp'], state='history')
        if links:
            item['references'] = [seq[k]['digest'] for k in links]
            out = features(images[n],[images[k] for k in links])
            item['state'] = 'registration'
            if out is not None:
                f = directory/(str(n)+'.npy')
                tmp = f.with_suffix('.tmp')
                with tmp.open('wb') as stream:
                    np.save(stream,out,allow_pickle=False)
                tmp.replace(f)
                item.update(state='ok',file=str(f.relative_to(folder)),sha=file_sha(f))
        for k in list(images):
            if seq[k]['stamp'] < row['stamp']-max(sum(h) for h in HISTORY):
                del images[k]
        results.append(item)
    lock(index,results)
    return results


def build(source, rows, folder, workers):
    require(1<=workers<=16, 'Check worker count')
    groups = partition(rows)
    folder.mkdir(mode=0o700,parents=True,exist_ok=True)
    lock(folder/'settings.json',dict(version=VERSION,shape=[H,W,C],history=HISTORY,
         code=file_sha(Path(__file__)),ids=[i['digest'] for i in rows]))
    outputs = []
    cv2.setNumThreads(1)
    with ThreadPoolExecutor(workers) as pool:
        jobs = [pool.submit(cache_group,source,folder,seq) for seq in groups]
        for n,job in enumerate(jobs):
            outputs.extend(job.result())
            if (n+1)%10==0 or n+1==len(jobs):
                print(folder.name,n+1,len(jobs),sum(x['state']=='ok' for x in outputs),flush=True)
    order = {r['digest']:i for i,r in enumerate(rows)}
    outputs.sort(key=lambda r:order[r['key']])
    lock(folder/'index.json',outputs)


def load(folder, row):
    path = (folder/row['file']).resolve()
    require(path.is_relative_to(folder.resolve()) and file_sha(path)==row['sha'],'Invalid input block')
    img = np.load(path,allow_pickle=False)
    require(img.shape==(H,W,C) and img.dtype==np.uint8, 'Invalid input shape')
    return img


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('dest',type=Path)
    parser.add_argument('parts',nargs='+',choices=('train','valid','timeline'))
    parser.add_argument('--workers',type=int,default=8)
    args = parser.parse_args()
    for part in args.parts:
        rows = manifest(args.root/'烟羽专用训练/history',part)
        build(args.root/'样本库',rows,args.dest/part,args.workers)

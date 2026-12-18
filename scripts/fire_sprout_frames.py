"""Full-resolution camera crops. Annotation-directed crops exist only on training dates."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
import os
from pathlib import Path

import cv2
import numpy as np
from scripts import fire_native_fit as native
from scripts import fire_plume_extract as archive
from scripts.fire_onset import read, require, fingerprint

maps = archive.maps
camera = native.camera
clips = camera.clips
seal = clips.maps.seal
DEV, REPLAY = maps.DEV, maps.REPLAY
HOME = '原图微烟复测'
EDGE = 192
BLOCK = 48
CHANNELS = 4
NATIVE = '机位时序响应'
SEED = 230498


def recipe(root):
    index = read(root/NATIVE/'detector/index.json',archive.DETECTOR)
    return dict(detector=index['files'],sources=maps.inventory(root),seed=SEED,
                edge=EDGE,block=BLOCK,holdout=list(native.HOLD),opencv=cv2.__version__,numpy=np.__version__,
                code=[fingerprint(Path(m).read_bytes()) for m in
                      (__file__,clips.__file__,camera.__file__,native.__file__)])


def fitting_labels(root):
    tags = clips.maps.manifest(root,'train',True)
    zones = native.holdout(tags)
    return {r['digest']:r['box'] for r in tags if r.get('box') and zones[r['digest']]=='train'
            and r['t']>=0}


def window(x,y,side,w,h):
    # Normalized origin and size are retained even if the camera clips one edge.
    return [(x-side/2)/w,(y-side/2)/h,side/w,side/h]


def guided(box,w,h,key):
    """Do not lose a positive because upstream detection missed or undersized it."""
    x,y,u,v = np.array(box)*[w,h,w,h]
    rng = np.random.default_rng(SEED+int(key[:16],16))
    longest = max(u-x,v-y)
    result = []
    for ratio in (2.2,3.5,5.,6.5):
        side = max(EDGE,min(max(w,h),ratio*longest))
        jitter = min(.235*side,max(0,(side-longest)*.4))
        dx,dy = rng.uniform(-jitter,jitter,2)
        result.append(dict(kind='label',score=0.,rect=window((x+u)/2+dx,(y+v)/2+dy,side,w,h)))
    return result


def change(frames):
    """Find local changes in the aligned field, including places with no detector response."""
    h,w = frames[0].shape
    now,recent,middle,first = [cv2.resize(f,(w//4,h//4),interpolation=cv2.INTER_AREA).astype(np.float32)
                               for f in frames]
    delta = now-(middle+first)*.5
    old = cv2.absdiff(middle,first)
    diff = now-recent
    picks = []
    for radius in (5,13,29):
        def contrast(x):
            wide = 3*radius
            return cv2.blur(x,(radius,radius))-cv2.blur(x,(wide,wide))
        s = contrast(delta)
        sign = np.sign(s)
        movement = np.maximum(0,sign*contrast(diff))
        noise = cv2.blur(old,(radius*2+1,)*2)
        score = (np.abs(s)+.35*movement)/(noise+5.)
        margin = max(8,radius//2)
        score[:margin] = score[-margin:] = 0
        score[:,:margin] = score[:,-margin:] = 0
        for _ in range(6):
            _,value,_,(x,y) = cv2.minMaxLoc(score)
            if value<.15:
                break
            picks.append((value,(x+.5)*w/score.shape[1],(y+.5)*h/score.shape[0],4.*radius))
            cv2.circle(score,(x,y),radius*2,0,-1)
    return sorted(picks,reverse=True)


def anchors(frames,boxes):
    h,w = frames[0].shape
    regions,xy = [],[]
    for p,(x,y,u,v) in boxes:
        require(0<=p<=1 and 0<=x<u<=1 and 0<=y<v<=1,'Damaged detector geometry')
        a,b = (x+u)*w/2,(y+v)*h/2
        side = max(EDGE,min(.75*min(h,w),4.5*max((u-x)*w,(v-y)*h)))
        regions.append(dict(kind='detector',score=p,rect=window(a,b,side,w,h)))
        xy.append((a,b))
    for value,x,y,length in change(frames):
        if all((x-a)**2+(y-b)**2>=70**2 for a,b in xy):
            regions.append(dict(kind='change',score=value,rect=window(x,y,max(EDGE,length*3.),w,h)))
            xy.append((x,y))
        if len(regions)>=len(boxes)+4:
            break
    return regions


def raster(frames,rect):
    h,w = frames[0].shape
    x,y,a,b = rect
    sx,sy = a*w/EDGE,b*h/EDGE
    mat = np.float32([[sx,0,x*w+sx/2-.5],[0,sy,y*h+sy/2-.5]])
    return np.stack([cv2.warpAffine(f,mat,(EDGE,EDGE),borderMode=cv2.BORDER_REPLICATE,
                                    flags=cv2.INTER_LINEAR|cv2.WARP_INVERSE_MAP) for f in frames])


def series(root,part,spec):
    src,rows = clips.dataset(root,part)
    original,series = clips.read(root,part)
    require(rows==original and spec['sources'][part]==fingerprint((root/clips.HOME/part/'index.json').read_bytes()),
            'Unrecognized camera archive')
    det = read(root/NATIVE/'detector'/(part+'.json'),spec['detector'][part])
    require(det['part']==part,'Wrong detector split')
    labels = fitting_labels(root) if part=='train' else {}
    packets = []
    for row,entry,obs in zip(rows,series,det['rows'],strict=True):
        require(all(row[k]==obs[k] for k in ('stamp','digest','group')),'Camera and detector differ')
        # The six-frame index is used only for the clock. Register original pixels independently.
        keys = [row['digest'],*entry['refs'][::-2]] if entry['refs'] else []
        require(not keys or len(keys)==CHANNELS,'Incorrect local history')
        packets.append((row,keys,obs['boxes'],labels.get(row['digest'])))
    return src,{r['digest']:r for r in rows},packets


def chunk(src,lookup,frames,part,dest,start,plan):
    name = dest/part/f'{start:05d}.json'
    binary = name.with_suffix('.bin')
    keys = [r['digest'] for r,*_ in frames]
    if name.exists():
        pin = fingerprint(name.read_bytes())
        unpack(name,pin,keys,plan,part,start)
        return pin

    @lru_cache(maxsize=8)
    def gray(key):
        item = lookup[key]
        path = (src/item['file']).resolve()
        require(path.is_relative_to(src),'Camera path outside archive')
        payload = clips.maps.checked(path,key)
        im = cv2.imdecode(np.frombuffer(payload,np.uint8),cv2.IMREAD_GRAYSCALE)
        require(im is not None and list(im.shape[::-1])==list(item['size']),'Bad source frame')
        return im

    result,tiles = [],[]
    for row,refs,boxes,target in frames:
        key = row['digest']
        item = dict(key=key,state='history',regions=[])
        result.append(item)
        if not refs:
            continue
        batch = camera.align([gray(k) for k in refs])
        if batch is None:
            item['state'] = 'unstable'
            continue
        item['state'] = 'ok'
        regions = anchors(batch,boxes)
        if target is not None:
            require(part=='train','Label-guided proposal outside fitting')
            regions.extend(guided(target,*row['size'],key))
        item['regions'] = regions
        tiles.extend(raster(batch,p['rect']) for p in regions)
    gray.cache_clear()
    digest = clips.maps.store(binary,np.asarray(tiles,np.uint8).tobytes())
    return seal(name,dict(plan=plan,part=part,start=start,rows=result,data=digest))


def unpack(name,pin,keys,plan,part,start):
    batch = read(name,pin)
    require(batch['plan']==plan and batch['part']==part and batch['start']==start
            and keys==[r['key'] for r in batch['rows']],'Changed crop provenance')
    data = clips.maps.checked(name.with_suffix('.bin'),batch['data'])
    tiles = np.frombuffer(data,np.uint8).reshape(-1,CHANNELS,EDGE,EDGE)
    count = 0
    for row in batch['rows']:
        require(row['state'] in ('ok','history','unstable') and (row['state']=='ok' or not row['regions']),
                'Invalid region state')
        for region in row['regions']:
            require(region['kind'] in ('detector','change') or (part=='train' and region['kind']=='label'),
                    'Unexpected reference annotation')
        count += len(row['regions'])
    require(len(tiles)==count,'Inconsistent native image count')
    return batch['rows'],tiles


def read_batches(root,part,spec,plan,pin):
    folder = root/HOME/part
    index = read(folder/'index.json',pin)
    require(index['plan']==plan and index['part']==part,'Unexpected split')
    _,_,packets = series(root,part,spec)
    for start,sha in zip(range(0,len(packets),BLOCK),index['chunks'],strict=True):
        keys = [r['digest'] for r,*_ in packets[start:start+BLOCK]]
        yield unpack(folder/f'{start:05d}.json',sha,keys,plan,part,start)


def build(root,parts,workers):
    clips.init()
    dest = root/HOME
    spec = recipe(root)
    plan = seal(dest/'crops.json',spec)
    print('crops',plan,flush=True)
    with ThreadPoolExecutor(workers) as pool:
        for part in parts:
            src,lookup,packets = series(root,part,spec)
            def work(start):
                return chunk(src,lookup,packets[start:start+BLOCK],part,dest,start,plan)
            checks = list(pool.map(work,range(0,len(packets),BLOCK)))
            print(part,seal(dest/part/'index.json',dict(part=part,plan=plan,chunks=checks)),flush=True)


if __name__=='__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('parts',nargs='+',choices=(*DEV,*REPLAY))
    parser.add_argument('--workers',type=int,default=12)
    args = parser.parse_args()
    build(args.root.resolve(),args.parts,args.workers)

"""Native image cutouts centered on a frozen peak. Training annotations are never replay inputs."""
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path
import argparse
import os

import cv2
import numpy as np

from scripts import fire_native_windows as camera, fire_motion_replay as replay
from scripts.fire_outline_peaks import clips, HOME, SELECTED, DEV, seal, sha
from scripts.fire_onset import require, read, serialize, fingerprint

PINS = dict(train='e037a53f866061157dc2d3b0bab624ed76199ccd6c17cc4ac18bc65cadc0a132',
            valid='8ceb13ed7a5214ca1fd29a8c8e52a6e71282279f4c837226fab3d03e82708ac7',
            ridge='13780fea36fd4d3c979caa8151717306f18cc9c7d71011785ef19be06e3564ac')
REPLAY = '48e6805776c07f57a5426245a2f3c33c2a0deac5d5984650e6b06e2de97ea2c8'
SIDE = 224
CHANNELS = 6
BLOCK = 48


def inputs(root, part):
    require(part in DEV+replay.PARTS,'Unknown partition')
    src, rows = clips.dataset(root, part)
    frames, entries = clips.read(root, part)
    require(frames == rows, 'Mismatched camera inventory')
    targets = {}
    if part in DEV:
        pred = read(root/HOME/'peaks'/(part+'.json'), PINS[part])['rows']
        if part == 'train':
            targets = {t['digest']:t['box'] for t in clips.maps.manifest(root,part,True)
                       if t['t']>=0 and t.get('box')}
    else:
        home = root/clips.HOME/'replay'
        stamps = {k:sha(home/(k+'.json')) for k in replay.PARTS}
        require(fingerprint(serialize(stamps)) == REPLAY, 'Replayed proposals changed')
        recipe = read(home/'plan.json')
        require(recipe == replay.recipe(root,recipe['device']), 'Changed motion recipe')
        result = read(home/(part+'.json'),stamps[part])
        require(result['plan'] == sha(home/'plan.json'), 'Bad peak source')
        replay.check(entries,result['rows'])
        pred = [dict(key=e['key'],**e['scores']['ordered']) for e in result['rows'] if e['state']=='ok']
    require([e['key'] for e in entries if e['state']=='ok']==[p['key'] for p in pred], 'Misaligned peaks')
    peaks = {item['key']:item for item in pred}
    return src,rows,[(r,e,peaks.get(e['key']),targets.get(e['key']))
                     for r,e in zip(rows,entries,strict=True)]


def region(box,w,h):
    # Keep a constant angular window for the given camera. Do not use the
    # proposed width as a substitute for measuring how far the smoke extends.
    a,b,c,d = box
    require(0<=a<c<=1 and 0<=b<d<=1,'Invalid peak')
    side = max(160,round(w/8))
    x,y = ((a+c)*w-side)/2, ((b+d)*h-side)/2
    return [x/w,y/h,side/w,side/h]


def sample(frame, rect, shift):
    h,w = frame.shape[:2]
    x,y,u,v = rect
    sx,sy = u*w/SIDE,v*h/SIDE
    grid = np.float32([[sx,0,x*w+(sx-1)/2-shift[0]], [0,sy,y*h+(sy-1)/2-shift[1]]])
    return cv2.warpAffine(frame,grid,(SIDE,SIDE),borderMode=cv2.BORDER_REPLICATE,
                          flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP)


def crop(images, shifts, rect):
    now = sample(images[0],rect,(0,0))
    gray = [cv2.cvtColor(now,cv2.COLOR_BGR2GRAY)]
    gray.extend(sample(im,rect,shift) for im,shift in zip(images[1:],shifts,strict=True))
    return np.dstack([*gray,now[:,:,0],now[:,:,2]])


def block(args):
    folder, part, offset, batch, files, source, protocol = args
    path = folder/f'{offset:05}.json'
    binary = path.with_suffix('.bin')
    if path.exists():
        value = read(path)
        require(value['protocol']==protocol and value['offset']==offset and
                value['keys']==[r['digest'] for r,*_ in batch] and sha(binary)==value['data'],
                'Invalid checkpoint')
        return sha(path)

    @lru_cache(maxsize=7)
    def image(key):
        row=files[key]
        name=(source/row['file']).resolve()
        require(name.is_relative_to(source),'Outside image store')
        raw=clips.maps.checked(name,key)
        color=cv2.imdecode(np.frombuffer(raw,np.uint8),cv2.IMREAD_COLOR|cv2.IMREAD_IGNORE_ORIENTATION)
        require(color is not None and list(color.shape[1::-1])==row['size'],'Bad image geometry')
        return color,cv2.cvtColor(color,cv2.COLOR_BGR2GRAY)

    views, buffers = [], []
    for row, entry, pred, truth in batch:
        key=row['digest']
        record=dict(key=key,state=entry['state'])
        views.append(record)
        if not pred:
            continue
        old = [image(k)[1] for k in entry['refs'][::-2]]
        require(len(old)==3, 'Missing prior frame')
        rgb,now = image(key)
        points=camera.prepare(now)
        shifts=[camera.displacement(now,b,points) for b in old]
        if any(v is None for v in shifts):
            record['state']='unaligned'
            continue
        record['peak']=pred
        for kind,box in [('observed',pred['box']),('training',truth)]:
            if box is None:
                continue
            require(kind=='observed' or part=='train','Label in a replay crop')
            rect=region(box,*row['size'])
            record[kind]=dict(rect=rect,index=len(buffers))
            buffers.append(crop([rgb,*old],shifts,rect).tobytes())
    stamp=clips.maps.store(binary,b''.join(buffers))
    return seal(path,dict(protocol=protocol,offset=offset,data=stamp,rows=views,
                          keys=[r['digest'] for r,*_ in batch]))


def spec(root, part):
    return dict(part=part,shape=[SIDE,SIDE,CHANNELS],cv=cv2.__version__,numpy=np.__version__,
                code=[sha(Path(m)) for m in (__file__,camera.__file__,clips.__file__)],
                input=sha(root/clips.HOME/part/'index.json'),peaks=PINS.get(part,REPLAY),
                selection=SELECTED)


def build(root,part,pool):
    src, rows, items=inputs(root,part)
    directory=root/HOME/'tiles'/part
    recipe=seal(directory/'recipe.json',spec(root,part))
    lookup={r['digest']:r for r in rows}
    jobs=[(directory,part,i,items[i:i+BLOCK],lookup,src,recipe) for i in range(0,len(items),BLOCK)]
    stamps=[]
    for n, stamp in enumerate(pool.map(block,jobs)):
        stamps.append(stamp)
        if n%20==0:
            print(part,n+1,len(jobs),flush=True)
    print(part,len(rows),seal(directory/'index.json',dict(protocol=recipe,blocks=stamps)),flush=True)


def load(root,part):
    directory=root/HOME/'tiles'/part
    manifest=read(directory/'index.json')
    require(read(directory/'recipe.json',manifest['protocol'])==spec(root,part),'Changed crop protocol')
    _,rows=clips.dataset(root,part)
    ix=0
    for j,pin in enumerate(manifest['blocks']):
        path=directory/f'{j*BLOCK:05}.json'
        block_data=read(path,pin)
        require(block_data['protocol']==manifest['protocol'] and block_data['offset']==ix,'Foreign block')
        payload=clips.maps.checked(path.with_suffix('.bin'),block_data['data'])
        pixels=np.frombuffer(payload,np.uint8).reshape(-1,SIDE,SIDE,CHANNELS)
        count=0
        for view in block_data['rows']:
            require(rows[ix]['digest']==view['key'] and (part=='train' or 'training' not in view),
                    'Image mismatch or leaked label')
            ix+=1
            for kind in ('observed','training'):
                if kind in view:
                    require(view[kind]['index']==count,'Reordered crop')
                    view[kind]['pixels']=pixels[count]
                    count+=1
            yield view
        require(len(pixels)==count,'Unused crop')
    require(ix==len(rows),'Missing crop')


if __name__=='__main__':
    os.umask(0o077)
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('root',type=Path)
    cli.add_argument('parts',nargs='+',choices=DEV+replay.PARTS+('replay',))
    cli.add_argument('--workers',type=int,default=6)
    args=cli.parse_args()
    clips.init()
    with ThreadPoolExecutor(args.workers) as workers:
        for partition in args.parts:
            for name in replay.PARTS if partition=='replay' else [partition]:
                build(args.root.resolve(),name,workers)

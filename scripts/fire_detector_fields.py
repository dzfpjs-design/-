"""Fixed camera evidence at all six scales, before box ranking. No future frames."""
import argparse
from pathlib import Path
from io import BytesIO
import json
from time import monotonic

import cv2
import numpy as np

from scripts.fire_detector_grid import (CELLS,EDGES,STEPS,batches,checked,checksum,datasets,
                                       require,restore,seal,store)
from scripts.fire_codec_views import groups

GRID = '6f95d4c14d2baed485536d52733bef819880c729a594a9892c9a21bf423925ac'
H,W = 96,128
LIMIT = 480
DEPTH = 6
WIDTH = 8


def fields(item,size):
    w,h = size
    require(128<=h<=w<=4096)
    result = []
    for data,edge in zip(np.split(item,[CELLS[0]]),EDGES,strict=True):
        sh = round(h*edge/w)
        pad = (edge-sh)//2
        start = 0
        for step in STEPS:
            side = edge//step
            n = side*side
            cells = data[start:start+n].reshape(side,side,5)
            start += n
            # Features stay on the grid. A weak location may have no retained proposal.
            x,y,bw,bh,p = np.moveaxis(cells,-1,0)
            cx = np.arange(side,dtype=np.float32)+.5
            scores = np.log1p(np.maximum(p,0)*1e8)/4-1.5
            plane = np.stack((scores, (x/step-cx)*.5,(y/step-cx[:,None])*.5,
                              np.log((bw+1)/step)-1,np.log((bh+1)/step)-1),axis=-1)
            # Map from the unpadded image directly to each head's cell centres.
            cols = (np.arange(W,dtype=np.float32)+.5)*side/W-.5
            rows = ((np.arange(H,dtype=np.float32)+.5)*sh/H+pad)/step-.5
            projected = cv2.remap(plane,*np.meshgrid(cols,rows),cv2.INTER_LINEAR,
                                  borderMode=cv2.BORDER_REPLICATE)
            result.append(projected)
    return np.stack(result)


def references(rows):
    lookup = [[] for _ in rows]
    for group in groups(rows):
        seen = []
        for i in group:
            now = rows[i]
            seen = [j for j in seen if 0<now['stamp']-rows[j]['stamp']<=LIMIT]
            references = [j for j in seen if rows[j]['size']==now['size']
                          and now['stamp']-rows[j]['stamp']>=20 and now['watch']!=rows[j]['watch']]
            lookup[i] = references[-DEPTH:]
            seen.append(i)
    return lookup


def join(current,previous):
    score = current[:,:,:,0]
    if not previous:
        extra = np.zeros((*score.shape,3),dtype=np.float32)
    else:
        stack = np.stack(previous)
        extra = np.stack((score-stack[-1],score-stack.mean(axis=0),
                          score-stack.max(axis=0)),axis=-1)
    x = np.concatenate((current,extra),axis=-1).clip(-5.,5.)
    return x.transpose(0,3,1,2).reshape(-1,H,W).astype(np.float16)


def run(root,encoded,source,out):
    cv2.setNumThreads(1)
    origin = json.loads(checked(source/'index.json',GRID))
    config = seal(out/'policy.json',dict(grid=GRID,window=LIMIT,history=DEPTH,
        size=[W,H],width=WIDTH,source=checksum(Path(__file__).read_bytes()),version=cv2.__version__))
    events = {}
    start = monotonic()
    for name,(_,rows) in datasets(root,encoded).items():
        previous = references(rows)
        recent = {}
        last = {j:i for i,vec in enumerate(previous) for j in vec}
        # The archived partitions are stored in stream order, never borrow a later image.
        require(all(all(j<i for j in seq) for i,seq in enumerate(previous)))
        cells = restore(source,name,rows,origin[name])
        files = {}
        for offset,batch in batches(rows):
            file = out/name/f'{offset:04}.json'
            args = dict(policy=config,keys=[x['watch'] for x in batch])
            exists = file.exists()
            cube = []
            for i,row in enumerate(batch,offset):
                tensor = fields(next(cells),row['size'])
                if not exists:
                    cube.append(join(tensor,[recent[j] for j in previous[i]]))
                if i in last:
                    recent[i] = tensor[:,:,:,0].copy()
                for j in previous[i]:
                    if last[j]==i:
                        del recent[j]
            if not exists:
                buf = BytesIO()
                np.save(buf,np.stack(cube),allow_pickle=False)
                seal(file,dict(**args,data=store(file.with_suffix('.npy'),buf.getvalue())))
            card = json.loads(file.read_bytes())
            require(all(card[k]==v for k,v in args.items()))
            checked(file.with_suffix('.npy'),card['data'])
            files[file.name] = checksum(file.read_bytes())
            if offset%768==0:
                print(name,offset,len(rows),round(monotonic()-start,1),flush=True)
        require(next(cells,None) is None)
        events[name] = seal(out/name/'index.json',dict(policy=config,blocks=files))
        print(name,events[name],flush=True)
    print('fields',seal(out/'index.json',events))


def load(out,name,items,pin):
    index = json.loads(checked(out/name/'index.json',pin))
    config = json.loads(checked(out/'policy.json',index['policy']))
    require(config['grid']==GRID and config['source']==checksum(Path(__file__).read_bytes()))
    result = np.empty((len(items),6*WIDTH,H,W),dtype=np.float16)
    for offset,batch in batches(items):
        file = out/name/f'{offset:04}.json'
        card = json.loads(checked(file,index['blocks'][file.name]))
        require(card['policy']==index['policy'] and card['keys']==[x['watch'] for x in batch])
        values = np.load(BytesIO(checked(file.with_suffix('.npy'),card['data'])),allow_pickle=False)
        require(values.shape==(len(batch),6*WIDTH,H,W) and values.dtype==np.float16 and np.isfinite(values).all())
        result[offset:offset+len(batch)] = values
    return result


if __name__=='__main__':
    p = argparse.ArgumentParser(description=__doc__)
    for k in ('root','encoded','source','dest'):
        p.add_argument(k,type=Path)
    a = p.parse_args()
    run(a.root,a.encoded,a.source,a.dest)

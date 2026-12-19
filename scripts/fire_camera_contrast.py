"""Measure the visibility of already marked development plumes. Never a detector or field signal."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
import argparse
import json

import numpy as np
from PIL import Image

from scripts.fire_bench import _read
from scripts.fire_camera_band import PINS,blocks
from scripts.fire_feature_maps import checked,seal
from scripts.fire_prior_cues import require
from scripts.fire_ridge_proposals import datasets,source

TRAIN = 'f04af92f8147b1c39a817877636642b06f8e69cea5f9bfd2789517b8b90c7168'
CONTOURS = 'c8f48612325c8feadce9673ea7254c04daecd3579fcd09cd8ed76fa352c9d128'
VIEWS = ('original','decoded','resized','watch','detail')


def files(root,encoded,folder):
    for name,(store,rows) in datasets(root,encoded).items():
        branch = folder/('train' if name=='train' else 'test')
        meta = branch/name
        idx = json.loads(checked(meta/'index.json',TRAIN if name=='train' else PINS[name]))
        items = [c for key,_ in blocks(rows) for c in json.loads(checked(meta/key,idx[key]))['items']]
        for row,card in zip(rows,items,strict=True):
            require(row['packet']==card['packet'])
        yield name,(branch,store,rows,items)


def views(root,pack,i,sample):
    branch,store,rows,items = pack
    item,card = rows[i],items[i]
    size = tuple(sample['size'])
    require(item['stamp']==sample['stamp'] and item['digest']==sample['digest'] and list(size)==card['size'])
    raw = _read(root/'样本库',dict(file=sample['file'],sha256=item['digest']))
    with Image.open(BytesIO(raw)) as original:
        require(original.size==size)
        yield original.convert('L')
    data = checked(branch/(card['packet']+'.rgb'),card['rgb'])
    image = Image.frombytes('RGB',size,data)
    yield image.convert('L')
    image.thumbnail((1280,720))
    yield image.convert('L')
    with Image.open(BytesIO(checked(store/(item['digest']+'.watch.jpg'),item['watch']))) as watch:
        require(image.size==watch.size==tuple(item['size']))
        yield watch.convert('L')
    payload = BytesIO()
    image.save(payload,format='JPEG',quality=92,optimize=False)
    with Image.open(BytesIO(payload.getvalue())) as fine:
        yield fine.convert('L')


def measure(gray,box):
    # Exact pixel coverage avoids turning a 2.5 pixel target into a 2 or 4 pixel box.
    w,h = gray.size
    a,b,c,d = box
    require(0<=a<c<=1 and 0<=b<d<=1)
    left,t,right,bot = a*w,b*h,c*w,d*h
    def axis(start,stop,n):
        width = stop-start
        lo,hi = max(0,start-width/2),min(n,stop+width/2)
        p = np.arange(np.floor(lo),np.ceil(hi))
        def weight(x,y):
            return np.maximum(0,np.minimum(y,p+1)-np.maximum(x,p))
        return int(p[0]),int(p[-1]+1),weight(start,stop),weight(lo,hi)
    x0,x1,ix,ox = axis(left,right,w)
    y0,y1,iy,oy = axis(t,bot,h)
    patch = np.asarray(gray.crop((x0,y0,x1,y1)),dtype=np.float64)
    inside = np.outer(iy,ix)
    around = np.maximum(0,np.outer(oy,ox)-inside)
    require(inside.sum()>0 and around.sum()>0)
    return float((inside*patch).sum()/inside.sum()-(around*patch).sum()/around.sum())


def score(samples,zero):
    # Change vs three most recent past observations of this location.
    # No image from a different view, a later time or a differently sized frame.
    history,controls = [],[]
    for t,features in samples:
        require(not history or t>history[-1][0])
        past = [v for stamp,v in history if 20<=t-stamp<=240][-3:]
        history.append((t,features))
        delta = None if len(past)<3 else features-np.median(np.stack(past),axis=0)
        if delta is not None and t<=zero-300:
            controls.append(abs(delta))
    if delta is None or len(controls)<8:
        return dict(backgrounds=len(controls),change=None,maximum=None)
    return dict(backgrounds=len(controls),change=delta.tolist(),maximum=np.max(controls,axis=0).tolist())


def contour_overlap(marks,item):
    if item['file'] not in marks:
        return None
    poly = np.asarray(marks[item['file']],dtype=float)/item['size']
    require(poly.ndim==2 and poly.shape[1]==2 and len(poly)>2)
    a,b = np.split(np.array(item['box']),2)
    c,d = poly.min(axis=0),poly.max(axis=0)
    cross = np.maximum(0,np.minimum(b,d)-np.maximum(a,c)).prod()
    return float(cross/((b-a).prod()+(d-c).prod()-cross))


def audit(root,encoded,folder):
    from scripts.fire_codec_train import earliest
    parts = source(root)
    marks = json.loads(checked(root/'样本库/labels/contours.json',CONTOURS))
    for name,pack in files(root,encoded,folder):
        if name not in parts:
            continue
        data = parts[name]
        zeros = earliest(data)
        by_view = defaultdict(list)
        for i,row in enumerate(data):
            by_view[row['group'],tuple(row['size'])].append(i)
        def examine(ids):
            ordered = sorted(ids,key=lambda i:data[i]['stamp'])
            targets = [i for i in ordered if data[i]['box'] and 0<=data[i]['t']<=60]
            if not targets:
                return []
            signal = defaultdict(list)
            for i in ordered:
                t = data[i]['stamp']
                todo = [j for j in targets if data[j]['stamp']>=t]
                if not todo:
                    break
                vals = [[measure(image,data[j]['box']) for j in todo] for image in views(root,pack,i,data[i])]
                for j,vector in zip(todo,np.array(vals).T,strict=True):
                    signal[j].append((t,vector))
            result = []
            for j in targets:
                event = data[j]
                a,b,c,d = event['box']
                result.append(dict(index=j,second=event['t'],day=event['event'],group=event['group'],
                                   width_3072=round((c-a)*3072,3),height_2048=round((d-b)*2048,3),
                                   contour_iou=contour_overlap(marks,event),
                                   same_view=score(signal[j],event['stamp']-event['t']),
                                   **score(signal[j],zeros[event['event']])))
            return result
        with ThreadPoolExecutor(5) as pool:
            result = sorted([v for group in pool.map(examine,by_view.values()) for v in group],key=lambda v:v['index'])
        pin = seal(folder/('visibility-'+name+'.json'),dict(views=VIEWS,records=result))
        print(name,len(result),pin,flush=True)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ('root','encoded','folder'):
        parser.add_argument(field,type=Path)
    args = parser.parse_args()
    audit(args.root.resolve(),args.encoded,args.folder)

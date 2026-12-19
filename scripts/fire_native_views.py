"""Frozen twin detector replay before and after scaling, with overlapping tiles."""
import argparse
from io import BytesIO
import json
from pathlib import Path
from time import monotonic

import cv2
import numpy as np

from generic_agents.smoke_detector import _decode
from scripts.fire_bench import checksum, _read, PRIMARY, SECONDARY
from scripts.fire_feature_maps import checked, seal, store
from scripts.fire_native_frames import blocks, SPLITS, archive
from scripts.fire_prior_cues import require
from scripts.fire_ridge_proposals import COUNT, Output, observe

INPUT = '2576dca88571195c293fa0c7e84cf802ad279922c86fc610dc3f87f4c1d6e529'
FRACTION = .58
PAIR = ('source','plain','native','native_tiles','watch_tiles')
CONTROL = ('native','native_tiles','watch_tiles')


def windows(h,w):
    require(w>=128 and h>=128)
    width,height = round(w*FRACTION),round(h*FRACTION)
    for y in (0,h-height):
        for x in (0,w-width):
            yield x,y,x+width,y+height


def project(boxes, bounds, h, w):
    x,y,r,b = bounds
    require(0<=x<r<=w and 0<=y<b<=h)
    points = boxes.copy()
    for j,left,size,total in [(0,x,r-x,w),(1,y,b-y,h)]:
        coords = points[...,j:4:2]
        coords[:] = (coords*size + left)/total
    return points


def inspect(camera, image, tiled):
    if not tiled:
        return observe(camera,image)[None]
    h,w = image.shape[:2]
    out = []
    for x,y,r,b in windows(h,w):
        crop = np.ascontiguousarray(image[y:b,x:r])
        out.append(project(observe(camera,crop),(x,y,r,b),h,w))
    return np.stack(out)


def snapshot(root,folder,encoded,source,native,arms,camera):
    require(native['packet']==source['packet'])
    raw = checked(folder/(native['packet']+'.rgb'),native['rgb'])
    w,h = native['size']
    require(w*h*3==len(raw) and 0<w*h<=16_000_000)
    frame = cv2.cvtColor(np.frombuffer(raw,np.uint8).reshape(h,w,3),cv2.COLOR_RGB2BGR)
    def encoded_image(mode):
        return _decode(checked(encoded/(source['digest']+'.'+mode+'.jpg'),source[mode]))
    for mode in arms:
        if mode=='source':
            img = _decode(_read(root,dict(file=source['file'],sha256=source['digest'])))
            require(img.shape==frame.shape)
        elif mode.startswith('native'):
            img = frame
        else:
            img = encoded_image(mode.removesuffix('_tiles'))
        yield inspect(camera,img,mode.endswith('_tiles'))


def views(group):
    return CONTROL if group=='days' else PAIR


def verify(card,group,policy,proof,keys):
    require(card['policy']==policy and card['proof']==proof and card['keys']==keys)
    return (len(keys),sum(4 if v.endswith('_tiles') else 1 for v in views(group)),2,COUNT,5)


def extract(root,encoded,folder,output,group,index,provider):
    from generic_agents.fire_compute import load_detector
    cv2.setNumThreads(1)
    records = json.loads(checked(folder/'input.json',INPUT))
    require(archive(root,encoded)==records)
    proofs = json.loads(checked(folder/group/'index.json',index))
    require(list(proofs)==[f for f,_ in blocks(records[group])])
    camera = load_detector(provider)
    require([camera.primary.digest,camera.secondary.digest]==[PRIMARY,SECONDARY])
    for detector in (camera.primary,camera.secondary):
        detector.model = Output(detector.model)
    modes = views(group)
    policy = seal(output/'policy.json',dict(input=INPUT,weights=[PRIMARY,SECONDARY],provider=provider,
        fraction=FRACTION,opencv=cv2.__version__,script=checksum(Path(__file__).read_bytes()),
        detector=checksum(Path(observe.__code__.co_filename).read_bytes())))
    encoded = encoded/('data/'+group if group!='days' else group)
    cards = {}
    start = monotonic()
    for pos,(file,batch) in enumerate(blocks(records[group])):
        native = json.loads(checked(folder/group/file,proofs[file]))
        require(native['input']==INPUT and len(native['items'])==len(batch))
        path = output/group/file
        keys = [v['watch'] for v in batch]
        if not path.exists():
            samples = [np.concatenate(list(snapshot(root,folder,encoded,s,v,modes,camera)))
                       for s,v in zip(batch,native['items'],strict=True)]
            buf = BytesIO()
            np.save(buf,np.stack(samples),allow_pickle=False)
            pin = store(path.with_suffix('.npy'),buf.getvalue())
            seal(path,dict(policy=policy,proof=proofs[file],keys=keys,data=pin))
        card = json.loads(path.read_bytes())
        shape = verify(card,group,policy,proofs[file],keys)
        matrix = np.load(BytesIO(checked(path.with_suffix('.npy'),card['data'])),allow_pickle=False)
        require(matrix.shape==shape and np.isfinite(matrix).all())
        cards[file] = checksum(path.read_bytes())
        if pos%4==0 or len(cards)==len(proofs):
            print(group,len(cards),len(proofs),round(monotonic()-start,1),flush=True)
    print(seal(output/group/'index.json',dict(policy=policy,proof=index,blocks=cards)),flush=True)


if __name__=='__main__':
    p = argparse.ArgumentParser(description=__doc__)
    for k in ('root','encoded','folder','output'):
        p.add_argument(k,type=Path)
    p.add_argument('group',choices=SPLITS)
    p.add_argument('index')
    p.add_argument('--provider',choices=('cpu','coreml'),required=True)
    a = p.parse_args()
    extract(a.root.resolve(),a.encoded,a.folder,a.output,a.group,a.index,a.provider)

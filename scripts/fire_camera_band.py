"""Offline paired views of a fixed horizon. No model-selected ROI or holdout input."""
import argparse
from io import BytesIO
import json
from pathlib import Path
from time import monotonic

import cv2
import numpy as np

from generic_agents.smoke_detector import _decode
from scripts.fire_bench import PRIMARY, SECONDARY, checksum
from scripts.fire_feature_maps import checked, seal, store
from scripts.fire_native_frames import archive, blocks
from scripts.fire_native_views import INPUT
from scripts.fire_prior_cues import require
from scripts.fire_ridge_proposals import COUNT, Output, datasets, observe

PINS = {
    'valid':'873f44fcffea4a17b51ee9ae630a1a9effa9d9243e7d40753b7035c3eb17b7fd',
    'timeline':'b8117677a6787586fbd1c4190b6135839584762aa23412ba526e23fd5828150f',
    'days':'1baeb0328f7a1a4def4ce5497f6f9df77fa5b36d40ac6560ebe2171454841ced',
}
ARMS = ('decoded','watch')


def rectangles(h,w):
    # Training set median labelled early centre y=0.494. Fixed for every frame.
    require(128<=h<=w<=4096 and w<=3*h)
    height = round(w*.15)
    width = height*3
    top = (h-height)//2
    return [(x,top,width,height) for x in (0,(w-width)//2,w-width)]


def fold(image):
    bounds = rectangles(*image.shape[:2])
    return np.concatenate([image[y:y+h,x:x+w] for x,y,w,h in bounds])


def restore(local,h,w):
    """Drop detections at internal seams before returning ordinary image coordinates."""
    require(local.shape[-1]==5 and np.isfinite(local).all())
    result = np.zeros_like(local)
    for n,(x,y,width,height) in enumerate(rectangles(h,w)):
        safe = ((local[...,1]*3 >= n+.02)&(local[...,3]*3 <= n+.98)&
                (local[...,0]<local[...,2])&(local[...,1]<local[...,3]))
        boxes = local[safe].copy()
        boxes[:,0:4:2] = (boxes[:,0:4:2]*width+x)/w
        boxes[:,1:4:2] = ((boxes[:,1:4:2]*3-n)*height+y)/h
        result[safe] = boxes
    return result


def snapshot(decoder,folder,item,native,camera):
    require(item['packet']==native['packet'])
    w,h = native['size']
    raw = checked(decoder/(item['packet']+'.rgb'),native['rgb'])
    require(len(raw)==w*h*3 and w*h<=16_000_000)
    a = cv2.cvtColor(np.frombuffer(raw,np.uint8).reshape(h,w,3),cv2.COLOR_RGB2BGR)
    b = _decode(checked(folder/(item['digest']+'.watch.jpg'),item['watch']))
    require(b.shape[:2]==tuple(item['size'][::-1]))
    return np.stack([restore(observe(camera,fold(frame)),*frame.shape[:2]) for frame in (a,b)])


def restore_part(card,config,folder,block,batch):
    path = folder/block
    info = json.loads(checked(path,card))
    require(info['config']==config and info['keys']==[row['watch'] for row in batch])
    data = np.load(BytesIO(checked(path.with_suffix('.npy'),info['data'])),allow_pickle=False)
    require(data.shape==(len(batch),len(ARMS),2,COUNT,5) and np.isfinite(data).all())
    require(data.dtype==np.float32 and data.min()>=0 and data.max()<=1)
    return data


def run(root,encoded,dest):
    from generic_agents.fire_compute import load_detector
    cv2.setNumThreads(1)
    data = datasets(root,encoded)
    decoder = dest/'decode'
    require(json.loads(checked(decoder/'input.json',INPUT))==archive(root,encoded))
    camera = load_detector('coreml')
    require([camera.primary.digest,camera.secondary.digest]==[PRIMARY,SECONDARY])
    for device in (camera.primary,camera.secondary):
        device.model = Output(device.model)
    folder = dest/'bands'
    config = seal(folder/'config.json',dict(inputs=PINS,arms=ARMS,source=checksum(Path(__file__).read_bytes()),
        primary=PRIMARY,secondary=SECONDARY))
    index = {}
    start = monotonic()
    for part,pin in PINS.items():
        frames,items = data[part]
        source = json.loads(checked(decoder/part/'index.json',pin))
        cards = {}
        for i,(block,batch) in enumerate(blocks(items)):
            path = folder/part/block
            if not path.exists():
                packet = json.loads(checked(decoder/part/block,source[block]))
                require(packet['input']==INPUT)
                values = [snapshot(decoder,frames,a,b,camera) for a,b in zip(batch,packet['items'],strict=True)]
                buf = BytesIO()
                np.save(buf,np.stack(values),allow_pickle=False)
                seal(path,dict(config=config,keys=[r['watch'] for r in batch],
                               data=store(path.with_suffix('.npy'),buf.getvalue())))
            cards[block] = checksum(path.read_bytes())
            restore_part(cards[block],config,folder/part,block,batch)
            if i%8==0:
                print(part,i,len(source),round(monotonic()-start,1),flush=True)
        require(set(source)==set(cards))
        index[part] = seal(folder/part/'index.json',dict(blocks=cards,config=config))
    print(seal(folder/'index.json',index),flush=True)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for k in ('root','encoded','dest'):
        parser.add_argument(k,type=Path)
    opt = parser.parse_args()
    run(opt.root.resolve(),opt.encoded,opt.dest)

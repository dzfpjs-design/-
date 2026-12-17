"""Local frozen DINOv2-S/14 patch features, never reads incident labels in inference."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import argparse
import json
import os
import time

import cv2
import numpy as np
import torch

from scripts.fire_fine_data import PINS as INPUTS,manifest
from scripts.fire_history_views import fingerprint
from scripts.fire_pair_data import freeze,sha
from scripts.fire_pair_train import digest
from scripts.fire_pair_background import checked


REVISION='ed25f3a31f01632728cabb09d1542f84ab7b0056'
PINS={
    'config.json':(547,'1809f83e3bdb1609a501a610ad4a742f4fd8ae44d72ca4aa0df52d1f2ac8628d'),
    'model.safetensors':(88249960,'ae1e99fcefd534ed978cdeb8326f08030c96e28b7a81ffcbc98a857c84d14be1')}
ENCODER='https://huggingface.co/facebook/dinov2-small/resolve/'+REVISION+'/'
NEW='8ed5730e135044c01135d4e2360eb585c3ed3c414545b1ac212489df2c7ac40f'
CONTROL='1e5438b0f5286b9b1af57a10346129b932be509a4b7f1ac40e6a6a251dd8545c'
PARTS=('train','valid','timeline','external.inputs','new','controls')
H,W,D=60,88,384
SIDE=32
STEP=28
PATCH=14
BLOCK=16


def acquire(folder,download):
    folder.mkdir(parents=True,exist_ok=True,mode=0o700)
    for name,(size,required) in PINS.items():
        path=folder/name
        if not path.is_file() and download:
            import requests
            with requests.get(ENCODER+name,timeout=(15,90),stream=True) as reply:
                if reply.status_code!=200 or not reply.url.startswith('https://'):
                    raise ValueError('Unavailable public encoder')
                content=reply.raw.read(size+1)
            if len(content)!=size or sha(content)!=required:
                raise ValueError('Untrusted response')
            temp=path.with_suffix('.part')
            temp.write_bytes(content)
            os.replace(temp,path)
        if path.is_symlink() or path.stat().st_size!=size or digest(path)!=required:
            raise ValueError('Changed weights')


def frames(root,part):
    source=root/'样本库'
    history=root/'烟羽专用训练'/'history'
    if part=='controls':
        source=root/'外部干扰'
        source_rows=json.loads(checked(source/'manifest.json',CONTROL))
        rows=[dict(file=r['file'],digest=r['sha256'],group=r['group'],stamp=r['timestamp'],site=r['site'])
              for r in source_rows]
    elif part=='new':
        source=root/'追加日期'
        rows=json.loads(checked(source/'inputs.json',NEW))
    else:
        if part not in INPUTS:
            raise ValueError('Unknown comparison')
        if part=='external.inputs':
            source=root/'外部烟羽'
        rows=manifest(history,part)
    return source,[r for r in rows if r.get('target',True)]


def image(root,meta):
    path=(root/meta['file']).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError('Image path')
    data=path.read_bytes()
    if sha(data)!=meta['digest']:
        raise ValueError('Changed input')
    img=cv2.imdecode(np.frombuffer(data,dtype=np.uint8),cv2.IMREAD_IGNORE_ORIENTATION|cv2.IMREAD_COLOR)
    if img is None or 'size' in meta and list(img.shape[1::-1])!=meta['size']:
        raise ValueError('Wrong dimensions')
    scaled=cv2.resize(img,(W*PATCH,H*PATCH),interpolation=cv2.INTER_AREA)
    return np.ascontiguousarray(scaled[:,:,::-1])


def tiles(a):
    # Four shared tokens for context, keep only the two inside tokens on each side.
    return np.stack([a[y*PATCH:(y+SIDE)*PATCH,x*PATCH:(x+SIDE)*PATCH]
                     for y in range(0,H-SIDE+1,STEP) for x in range(0,W-SIDE+1,STEP)])


def stitch(z):
    n,views,tokens,c=z.shape
    if views!=6 or tokens!=SIDE*SIDE:
        raise ValueError('Unexpected patch layout')
    z=z.reshape(n,2,3,SIDE,SIDE,c)
    def row(v):
        return torch.cat((v[:,0,:,:30],v[:,1,:,2:30],v[:,2,:,2:]),dim=2)
    return torch.cat((row(z[:,0])[:,:30],row(z[:,1])[:,2:]),dim=1)


def encode(net,images,device):
    output=[]
    with torch.inference_mode():
        mean=torch.tensor([.485,.456,.406],device=device)
        std=torch.tensor([.229,.224,.225],device=device)
        for i in range(0,len(images),2):
            x=torch.from_numpy(np.concatenate([tiles(a) for a in images[i:i+2]])).to(device)
            pixels=((x.float()/255.-mean)/std).permute(0,3,1,2).contiguous()
            sequence=net(pixel_values=pixels).last_hidden_state[:,1:,:]
            z=stitch(sequence.reshape(-1,6,SIDE*SIDE,D))
            output.append(z.half().cpu().numpy())
    features=np.concatenate(output)
    if not np.isfinite(features).all():
        raise ValueError('Invalid image features')
    return features


def load_chunk(path, keys):
    meta=json.loads(path.with_suffix('.json').read_bytes())
    if meta['keys']!=keys or digest(path)!=meta['sha256']:
        raise ValueError('Incomplete feature block')
    a=np.load(path,allow_pickle=False)
    if a.shape!=(len(keys),H,W,D) or a.dtype!=np.float16:
        raise ValueError('Wrong encoder grid')
    return a


def index(work,part,rows):
    keys=[r['digest'] for r in rows]
    directory=work/'cache'/part
    directory.mkdir(mode=0o700,parents=True,exist_ok=True)
    freeze(directory/'order.json',keys)
    for i in range(0,len(keys),BLOCK):
        yield directory/(str(i)+'.npy'),keys[i:i+BLOCK],rows[i:i+BLOCK]


def tensor(work,part,rows):
    return np.concatenate([load_chunk(path,keys) for path,keys,_ in index(work,part,rows)])


def run(root,work,device,download):
    from transformers import Dinov2Config,Dinov2Model,__version__
    from safetensors.torch import load_file
    acquire(work/'encoder',download)
    cv2.setNumThreads(1)
    torch.set_num_threads(4)
    pin=dict(encoder=REVISION,source=digest(Path(__file__)),transformers=__version__,
             torch=str(torch.__version__),device=device,cv=cv2.__version__)
    freeze(work/'features.json',pin)
    config=Dinov2Config.from_json_file(str(work/'encoder'/'config.json'))
    net=Dinov2Model(config)
    net.load_state_dict(load_file(str(work/'encoder'/'model.safetensors'),device='cpu'),strict=True)
    net.eval().to(device)
    inputs={k:frames(root,k) for k in PARTS}
    seen=set()
    start=time.monotonic()
    for part,(folder,rows) in inputs.items():
        keys={r['digest'] for r in rows}
        if len(keys-seen)!=len(rows):
            raise ValueError('Repeated exposure')
        seen.update(keys)
        with ThreadPoolExecutor(4) as pool:
            for path,batch,subset in index(work,part,rows):
                info=path.with_suffix('.json')
                if path.exists() and info.exists():
                    load_chunk(path,batch)
                    continue
                imgs=list(pool.map(lambda r:image(folder,r),subset))
                values=encode(net,imgs,device)
                tmp=path.with_suffix('.part')
                with tmp.open('wb') as f:
                    np.save(f,values,allow_pickle=False)
                os.replace(tmp,path)
                freeze(info,dict(keys=batch,sha256=digest(path)))
                if int(path.stem)%160==0:
                    print(part,path.stem,len(rows),round(time.monotonic()-start,1),flush=True)
        freeze(work/'cache'/part/'completed.json',dict(n=len(rows),identity=fingerprint([r['digest'] for r in rows])))
        print('complete',part,len(rows),round(time.monotonic()-start,1),flush=True)


if __name__=='__main__':
    os.umask(0o077)
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('root',type=Path)
    p.add_argument('work',type=Path)
    p.add_argument('--download',action='store_true')
    p.add_argument('--device',choices=['cpu','mps','cuda'],default='cpu')
    run(**vars(p.parse_args()))

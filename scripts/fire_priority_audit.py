"""Measure the frozen independent localizer on all matched frames, including silent ones."""
import argparse
import os
from pathlib import Path
from time import monotonic

import cv2
import torch
import numpy as np

from scripts.fire_vision_cache import acquire,encode,image
from scripts.fire_vision_train import Detector,score
from scripts.fire_vision_predict import verify,read
from scripts.fire_vision_compare import center,fit
from scripts.fire_priority_result import join
from scripts.fire_pair_data import sha,freeze


def predict(source,work,device):
    from transformers import Dinov2Model,Dinov2Config
    from safetensors.torch import load_file
    cv2.setNumThreads(1)
    torch.set_num_threads(4)
    acquire(work/'encoder',False)
    backbone=Dinov2Model(Dinov2Config.from_json_file(str(work/'encoder'/'config.json')))
    backbone.load_state_dict(load_file(str(work/'encoder'/'model.safetensors'),device='cpu'))
    backbone.eval().to(device)
    selected=verify(work,device)
    net=Detector()
    net.load_state_dict(torch.load(selected,map_location='cpu',weights_only=True))
    net.eval().to(device)
    out=work/'local'
    rows=read(source/'inputs.json')
    if sha((source/'inputs.json').read_bytes())!='256fe2302ec965a096fcb59a7c68a05d5c66fa5acfcdb35c794792b60824cea0':
        raise ValueError('Changed evaluation set')
    limit=read(out/'limits.json')['single']
    result=[]
    durations=[]
    for i in range(0,len(rows),4):
        batch=rows[i:i+4]
        start=monotonic()
        views=[image(source,r) for r in batch]
        z=encode(backbone,views,device)
        returned=score(net,torch.from_numpy(z),device)
        durations.append((monotonic()-start)*1000/len(batch))
        for item,guesses in zip(batch,returned,strict=True):
            result.append(dict(key=item['sha256'],box=guesses[0]['box'] if guesses[0]['score']>limit else None))
    freeze(out/'matched.single.json',dict(model=sha(selected.read_bytes()),limit=limit,rows=result))
    if not (out/'matched.time.json').exists():
        freeze(out/'matched.time.json',dict(device=device,batch=4,ms_per_image=durations))
    print('observed',len(result),'ms/image, batch 4',np.percentile(durations,[50,95]))


def audit(source,work):
    out=work/'local'
    fixed=read(out/'matched.single.json')
    if fixed['limit']!=read(out/'limits.json')['single'] or fixed['model']!=read(out/'selected.json')['digest']:
        raise ValueError('Changed model')
    rows=join(source,out)
    targets=read(source/'labels.json')
    results=[]
    for item,trial,ref in zip(rows,fixed['rows'],targets,strict=True):
        if not trial['key']==item['key']==ref['sha256']:
            raise ValueError('Unrelated image')
        results.append(dict(key=trial['key'],truth=ref['boxes'],split=item['split'],base=item['box'],
                            vision=trial['box'],added=item['box'] or trial['box']))
    summary={}
    for part in ('matched','extended','pool','all'):
        items=[r for r in results if part=='all' or r['split']==part]
        summary[part]={}
        for k in ('base','vision','added'):
            summary[part][k]=dict(alert=sum(bool(r['truth'] and r[k]) for r in items),
                center=sum(center(r[k],r['truth']) for r in items),
                localized=sum(fit(r[k],r['truth']) for r in items),
                false=sum(bool(not r['truth'] and r[k]) for r in items))
    freeze(out/'matched.single-audit.json',dict(summary=summary,details=results))
    for k,v in summary['all'].items():
        print(k,v)


if __name__=='__main__':
    os.umask(0o077)
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('source',type=Path)
    p.add_argument('work',type=Path)
    p.add_argument('mode',choices=['predict','audit'])
    p.add_argument('--device',choices=['cpu','mps','cuda'],default='cpu')
    args=p.parse_args()
    if args.mode=='predict':
        predict(args.source,args.work,args.device)
    else:
        audit(args.source,args.work)

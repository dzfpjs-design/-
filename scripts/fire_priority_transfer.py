"""Out-of-time, same-source matched camera test. Freeze both ranking variants before labeling."""
import argparse
import os
import json
from pathlib import Path
from datetime import date

import cv2
import torch
import numpy as np

from scripts.fire_vision_priority import population,rank,descriptor
from scripts.fire_vision_cache import acquire,encode,image
from scripts.fire_pair_data import freeze,sha


def blind(root,work,source,manifest,primary,dest,device):
    from safetensors.torch import load_file
    from transformers import Dinov2Config,Dinov2Model
    cv2.setNumThreads(1)
    torch.set_num_threads(4)
    acquire(work/'encoder',False)
    cfg=Dinov2Config.from_json_file(str(work/'encoder'/'config.json'))
    model=Dinov2Model(cfg)
    model.load_state_dict(load_file(str(work/'encoder'/'model.safetensors'),device='cpu'))
    model.eval().to(device)
    predictions=json.loads(primary.read_bytes())
    raw=manifest.read_bytes()
    if sha(raw)!=predictions['source']:
        raise ValueError('Switched inputs')
    records=json.loads(raw)
    practice=[r for r in population(root,work) if r['existing']]
    expected=json.loads((work/'local'/'existing.order.json').read_bytes())['outputs']
    if len(practice)!=188 or any(
            a[k]!=b[k] for a,b in zip(expected,practice,strict=True)
            for k in ('key','site','day','existing','smoke','located','raw')):
        raise ValueError('Earlier cohort changed')
    known={r['key'] for r in practice}
    known_days={r['day'] for r in practice}
    results=[]
    pending=[]
    for item,decision in zip(records,predictions['results'],strict=True):
        key=decision['digest']
        site=item['site']
        when=date.fromisoformat(item['source_date']).toordinal()
        if key!=item['sha256'] or key in known or when in known_days:
            raise ValueError('Repeat or shuffled evaluation target')
        known.add(key)
        row=dict(**decision,score=None,other_station=None)
        results.append(row)
        if decision['trigger']:
            if not decision['box']:
                raise ValueError('Alert without a region')
            frame=image(source,dict(file=item['file'],digest=key))
            pending.append((row,site,frame))
    vectors=[]
    for i in range(0,len(pending),4):
        batch=pending[i:i+4]
        grids=encode(model,[p[-1] for p in batch],device)
        for (row,site,_),z in zip(batch,grids,strict=True):
            vectors.append((row,site,descriptor(z,row['box'],row['raw'])))
    for station in [None]+sorted({site for _,site,_ in vectors}):
        examples=[e for e in practice if e['site']!=station]
        batch=[v for v in vectors if station is None or v[1]==station]
        if not batch:
            continue
        x=np.stack([e['descriptor'] for e in examples])
        y=np.asarray([e['smoke'] for e in examples],dtype=float)
        output=rank(x,y,np.stack([v[2] for v in batch]))
        for (row,_,_),value in zip(batch,output,strict=True):
            row['score' if station is None else 'other_station']=float(value)
    lock=dict(source=sha(raw),primary=sha(primary.read_bytes()),
        training=sha((work/'local'/'existing.order.json').read_bytes()),
        code=sha(Path(__file__).read_bytes()),results=results)
    freeze(dest,lock)
    print('completed',len(results),'preserved review decisions')


if __name__=='__main__':
    os.umask(0o077)
    p=argparse.ArgumentParser(description=__doc__)
    for k in ('root','work','source','manifest','primary','dest'):
        p.add_argument(k,type=Path)
    p.add_argument('--device',choices=['cpu','mps','cuda'],default='cpu')
    blind(**vars(p.parse_args()))

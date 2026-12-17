"""Fine-tune a compact smoke localizer on small targets and real hard negatives."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import time

import cv2
import numpy as np
import torch

from scripts.fire_fine_data import HEIGHT, WIDTH, PINS, manifest, load, difficult, patch
from scripts.fire_history_views import PINS as WEIGHTS
from scripts.fire_pair_model import PlumeNet, best, loss
from scripts.fire_pair_train import digest, iou
from scripts.fire_pair_data import freeze


EPOCHS = 28
BATCH = 32
SEED = 176411
HOLDOUT = (1536,960)


def initialize(folder, device):
    source = folder.parent/'net1'/'weights-40.pt'
    if digest(source)!=WEIGHTS[0]:
        raise ValueError('Unexpected starting point')
    model = PlumeNet()
    model.load_state_dict(torch.load(source,map_location='cpu',weights_only=True))
    return model.to(device)


def prepare(images, device):
    # Inputs are BGR interleaved. Reduce to RGB and signed change; dim changes
    # present against only one old frame. The appearance branch remains intact.
    x = torch.from_numpy(images).to(device).permute(0,3,1,2).float()
    a,b,c = (p.flip(1) for p in x.chunk(3,dim=1))
    d,e = a-b,a-c
    minimum = torch.where(d.abs()<e.abs(),d,e)
    delta = torch.where(d*e>0,minimum,0.)*.65 + .175*(d+e)
    return torch.cat([a/96.-1.4,(delta/12.).clamp(-4.,4.)],1).contiguous()


def sample(entry, rng):
    r,_,_,f,centers = entry
    if r['box']:
        l,t,x,y = r['box']
        size = max(WIDTH*(x-l),HEIGHT*(y-t))
        side = int(np.clip(size*rng.uniform(3.5,10.),rng.integers(208,369),736))
        a,box = patch(f,r['box'],rng,side)
    else:
        point = centers[rng.integers(0,len(centers))] if rng.random()<.66 else None
        a,box = patch(f,None,rng,int(rng.integers(208,737)),point)
    # Joint exposure augmentation; small independent alignment and light drift.
    gain = rng.uniform(.73,1.18)
    a = cv2.addWeighted(a,gain,a,0.,rng.uniform(-17.,17.))
    for start in (3,6):
        if rng.random()<.4:
            dx,dy = rng.uniform(-.8,.8,2)
            old = cv2.warpAffine(a[:,:,start:start+3],np.float32([[1,0,dx],[0,1,dy]]),
                            a.shape[1::-1],borderMode=cv2.BORDER_REFLECT_101)
            a[:,:,start:start+3] = cv2.addWeighted(old,1.,old,0.,rng.uniform(-3.,3.))
    return a,box


def minibatch(args):
    entries,seed = args
    rng = np.random.default_rng(seed)
    rows = [sample(d,rng) for d in entries]
    return tuple(np.stack(col) for col in zip(*rows))


def validation(net, data, device):
    guesses = []
    net.eval()
    with torch.inference_mode():
        for i in range(0,len(data),4):
            batch = data[i:i+4]
            images = np.stack([v[1] for v in batch])
            guesses += list(best(net(prepare(images,device))))
    negative = [p['score'] for (r,_),p in zip(data,guesses,strict=True) if r['t']<0]
    limit = max(.25,max(negative))
    matched = [(iou((r['box'],p['box'])) if p['score']>limit else 0.)
               for (r,_),p in zip(data,guesses,strict=True) if r['box']]
    return dict(negative=len(negative),positive=len(matched),limit=limit,
                matches=sum(v>=.5 for v in matched),utility=sum(v+.5*(v>=.5) for v in matched))


def protocol(device):
    files = ['fire_fine_data','fire_fine_train','fire_pair_model','fire_pair_train']
    return dict(seed=SEED,device=device,torch=str(torch.__version__),cv=cv2.__version__,numpy=np.__version__,
        epochs=EPOCHS,batch=BATCH,weights=WEIGHTS[0],
        sources={f:digest(Path(__file__).with_name(f+'.py')) for f in files},
        inputs={k:PINS[k] for k in ['train','valid']})


def train(root, folder, output, device):
    cv2.setNumThreads(1)
    torch.set_num_threads(4)
    torch.manual_seed(SEED)
    output.mkdir(parents=True,mode=0o700,exist_ok=True)
    config = protocol(device)
    freeze(output/'protocol.json',config)
    if (output/'selected.json').exists():
        print('selection already saved')
        return
    training,valid = [manifest(folder,k) for k in ['train','valid']]
    for key in ('site','event','digest'):
        if {r[key] for r in training} & {r[key] for r in valid}:
            raise ValueError('Validation overlap')
    print('loading',len(training),len(valid),flush=True)
    model = initialize(folder,device)
    optimizer = torch.optim.AdamW(model.parameters(),lr=.0005,weight_decay=.003)
    checkpoint = output/'resume.pt'
    log = []
    if checkpoint.exists():
        item = torch.load(checkpoint,map_location='cpu',weights_only=True)
        if item['config']!=config:
            raise ValueError('Checkpoint incompatible')
        model.load_state_dict(item['model'])
        optimizer.load_state_dict(item['optimizer'])
        log = item['log']
    train_set = load(root,training)
    print('training coverage',dict(Counter(v[2] for v in train_set)),flush=True)
    entries = [(*x,None if x[0]['box'] else difficult(x[-1])) for x in train_set if x[-1] is not None]
    validation_set = [(r,cv2.resize(frame,HOLDOUT,interpolation=cv2.INTER_LINEAR))
                      for r,_,_,frame in load(root,valid) if frame is not None]
    labels = [i for i,r in enumerate(entries) if r[0]['box']]
    early = [i for i in labels if entries[i][0]['t']<=60]
    negative = [i for i,r in enumerate(entries) if not r[0]['box'] and r[0]['t']<0]
    print('ready',len(labels),len(early),len(negative),len(validation_set),flush=True)
    if len(early)<40 or len(negative)<300:
        raise ValueError('Insufficient coverage')
    start = time.monotonic()
    for epoch in range(len(log)+1,EPOCHS+1):
        model.train()
        rng = np.random.default_rng(SEED+epoch)
        lr=.00065*(.05+.95*np.cos(np.pi*(epoch-1)/(2*EPOCHS))**2)
        optimizer.param_groups[0]['lr'] = float(lr)
        # Every full epoch contains positive crops, early positives and hard background.
        draws = []
        for j in range(32):
            ids = np.r_[rng.choice(labels,13,replace=False),rng.choice(early,7,replace=False),
                        rng.choice(negative,12,replace=False)]
            draws.append(([entries[i] for i in rng.permutation(ids)],SEED+epoch*1000+j))
        losses = []
        with ThreadPoolExecutor(4) as pool:
            for images,y in pool.map(minibatch,draws):
                optimizer.zero_grad(set_to_none=True)
                out = model(prepare(images,device))
                objective = loss(out,torch.from_numpy(y).to(device))
                objective.backward()
                torch.nn.utils.clip_grad_norm_(model.parameters(),8.)
                optimizer.step()
                losses.append(objective.detach())
        value = float(torch.stack(losses).mean().cpu())
        if not np.isfinite(value):
            raise ValueError('Non-finite optimization')
        entry = dict(epoch=epoch,loss=value)
        if epoch%4==0:
            entry.update(validation(model,validation_set,device))
            file = output/f'weights-{epoch}.pt'
            torch.save(model.state_dict(),file)
            entry.update(file=file.name,sha256=digest(file))
        log.append(entry)
        part = output/'restart.part'
        torch.save(dict(log=log,config=config,model=model.state_dict(),optimizer=optimizer.state_dict()),part)
        os.replace(part,checkpoint)
        print(epoch,round(value,3),entry.get('matches'),int(time.monotonic()-start),flush=True)
    freeze(output/'training.json',log)
    winner = max([r for r in log if 'utility' in r],key=lambda r:r['utility'])
    freeze(output/'selected.json',winner)
    print('selected',winner['epoch'],winner['matches'],winner['positive'],flush=True)


if __name__=='__main__':
    os.umask(0o077)
    p=argparse.ArgumentParser(description=__doc__)
    for name in ('root','folder','output'):
        p.add_argument(name,type=Path)
    p.add_argument('--device',choices=['cpu','mps','cuda'],default='cpu')
    train(**vars(p.parse_args()))

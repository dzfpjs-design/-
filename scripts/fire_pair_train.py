"""Offline research only. Train on the preassigned train sites, select on valid."""
from concurrent.futures import ThreadPoolExecutor
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import time

from scripts.fire_pair_model import PlumeNet, crop_pair, read_pair, prepare, loss, best, VERSION
from scripts.fire_pair_data import freeze, save
import cv2
import numpy as np
import torch

SEED=240617
BATCH=24
EPOCHS=44


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def iou(pair):
    first,second=pair
    x,y,u,v=first
    l,t,r,b=second
    intersection=max(0,min(u,r)-max(x,l))*max(0,min(v,b)-max(y,t))
    return intersection/((u-x)*(v-y)+(r-l)*(b-t)-intersection)


def load_samples(root, rows):
    with ThreadPoolExecutor(5) as pool:
        return list(pool.map(lambda r:read_pair(root,r),rows))


def predict(net,frames,device):
    net.eval()
    with torch.inference_mode():
        for i in range(0,len(frames),6):
            x=prepare(torch.from_numpy(np.stack(frames[i:i+6])).to(device)).contiguous()
            yield from best(net(x))


def choose(rows, predictions):
    # The operating point can only look at the validation sites. Require
    # no pre-onset triggers there. With few views this is very uncertain.
    cutoff=max([.20]+[p['score']+.01 for r,p in zip(rows,predictions,strict=True) if r['t']<0])
    cutoff=min(1.,cutoff)
    matched=[(iou((r['box'],p['box'])) if p['score']>=cutoff else 0.)
             for r,p in zip(rows,predictions,strict=True) if r['box']]
    return sum(x+.5*(x>=.5) for x in matched)/len(matched),cutoff


def train(root, folder, work, device):
    cv2.setNumThreads(1)
    torch.set_num_threads(4)
    torch.manual_seed(SEED)
    work.mkdir(mode=0o700,parents=True,exist_ok=True)
    sources=[Path(__file__),Path(__file__).with_name('fire_pair_model.py'),
             Path(__file__).with_name('fire_pair_data.py')]
    pin=dict(version=VERSION,seed=SEED,epochs=EPOCHS,batch=BATCH,device=device,
             sources={f.name:digest(f) for f in sources},torch=str(torch.__version__),
             inputs={k:digest(folder/(k+'.json')) for k in ('train','valid')})
    freeze(work/'protocol.json',pin)
    if (work/'selected.json').exists():
        print('sealed',flush=True)
        return
    a,b=[json.loads((folder/(k+'.json')).read_text()) for k in ('train','valid')]
    for data,name in [(a,'train'),(b,'valid')]:
        if not data or any(r['split']!=name for r in data):
            raise ValueError('Unexpected split')
    for key in ('event','site'):
        if {r[key] for r in a}&{r[key] for r in b}:
            raise ValueError('Leaking station or fire date')
    net=PlumeNet().to(device)
    optimizer=torch.optim.AdamW(net.parameters(),lr=.0015,weight_decay=.001)
    checkpoint=work/'resume.pt'
    start=0
    history=[]
    if checkpoint.exists():
        state=torch.load(checkpoint,map_location='cpu',weights_only=True)
        if state['protocol']!=pin:
            raise ValueError('Checkpoint mismatch')
        net.load_state_dict(state['model'])
        optimizer.load_state_dict(state['optimizer'])
        history=state['history']
        start=history[-1]['epoch']
    print('loading',len(a),len(b),start,flush=True)
    train_data,validation=load_samples(root,a),load_samples(root,b)
    init=time.monotonic()
    for epoch in range(start+1,EPOCHS+1):
        rng=np.random.default_rng(SEED+epoch)
        learning_rate=.0015*min(1.,epoch/3.)*(.06+.94*np.cos(np.pi*(epoch-1)/(2*EPOCHS))**2)
        for group in optimizer.param_groups:
            group['lr']=float(learning_rate)
        net.train()
        indices=rng.permutation(len(a))
        running=[]
        for i in range(0,len(indices),BATCH):
            sub=indices[i:i+BATCH]
            if len(sub)<2:
                continue
            batch=[crop_pair(train_data[j],a[j]['box'],rng) for j in sub]
            xx,yy=map(np.stack,zip(*batch))
            x=prepare(torch.from_numpy(xx).to(device)).contiguous()
            truth=torch.from_numpy(yy).to(device)
            optimizer.zero_grad(set_to_none=True)
            out=net(x)
            objective=loss(out,truth)
            objective.backward()
            torch.nn.utils.clip_grad_norm_(net.parameters(),10.)
            optimizer.step()
            running.append(objective.detach())
        train_loss=float(torch.stack(running).mean())
        if not np.isfinite(train_loss):
            raise ValueError('Non-finite loss')
        metrics=dict(epoch=epoch,loss=train_loss)
        if epoch%4==0:
            pred=list(predict(net,validation,device))
            quality,cutoff=choose(b,pred)
            file=work/f'weights-{epoch}.pt'
            tmp=work/'weights.part'
            torch.save({k:v.cpu() for k,v in net.state_dict().items()},tmp)
            tmp.replace(file)
            save(work/f'valid-{epoch}.json',pred)
            metrics.update(utility=quality,cutoff=cutoff,file=file.name,sha256=digest(file))
        history.append(metrics)
        torch.save(dict(history=history,protocol=pin,model=net.state_dict(),
                        optimizer=optimizer.state_dict()),work/'resume.part')
        (work/'resume.part').replace(checkpoint)
        save(work/'history.json',history)
        print(epoch,round(train_loss,4),round(metrics.get('utility',0.),4),
              round(metrics.get('cutoff',0.),4),round(time.monotonic()-init,1),flush=True)
    choice=max((r for r in history if 'utility' in r),key=lambda r:r['utility'])
    freeze(work/'selected.json',{**choice,'protocol':digest(work/'protocol.json')})
    print('selected',choice['epoch'],choice['cutoff'],flush=True)


if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('root','folder','work'):
        parser.add_argument(name,type=Path)
    parser.add_argument('--device',choices=['cpu','mps','cuda'],default='cpu')
    train(**vars(parser.parse_args()))

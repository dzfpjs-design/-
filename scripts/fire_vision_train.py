"""Learn a localized heatmap over frozen DINOv2 tokens, with a disjoint validation set."""
import argparse
import math
import os
from pathlib import Path

import cv2
import numpy as np
import torch
from torch import nn
import torch.nn.functional as F

from scripts.fire_vision_cache import D,H,W,frames,tensor
from scripts.fire_pair_train import digest,iou
from scripts.fire_pair_data import freeze

SEED=418101
EPOCHS=36
BATCH=24


def block(a,b,size=3):
    return nn.Sequential(nn.Conv2d(a,b,size,padding=size//2,bias=False),nn.BatchNorm2d(b),nn.SiLU())


class Detector(nn.Module):
    def __init__(self):
        super().__init__()
        self.local=nn.Sequential(nn.Dropout2d(.14),block(D,80,1),block(80,56,1))
        self.context=nn.Sequential(block(56,56),block(56,56))
        self.mix=nn.Sequential(nn.Dropout2d(.10),block(112,64,1),block(64,48))
        self.location=nn.Sequential(block(48,32),nn.Conv2d(32,1,1))
        self.radius=nn.Sequential(block(48,32),nn.Conv2d(32,4,1))
        nn.init.constant_(self.location[-1].bias,-5.)

    def forward(self,x):
        a=self.local(x.float().permute(0,3,1,2).contiguous()*.4)
        b=self.mix(torch.cat((a,self.context(a)),dim=1))
        return torch.cat([self.location(b),self.radius(b)],dim=1)


def objective(output,truth):
    n,_,h,w=output.shape
    x1,y1,x2,y2=[v.reshape(n,1,1) for v in truth.unbind(1)]
    valid=(x2>x1).float()
    y=torch.arange(h,dtype=output.dtype,device=output.device).reshape(1,h,1)+.5
    x=torch.arange(w,dtype=output.dtype,device=output.device).reshape(1,1,w)+.5
    dx=(x1+x2)*(.5*w)-x
    dy=(y1+y2)*(.5*h)-y
    bw=((x2-x1)*w).clamp(min=.12)
    bh=((y2-y1)*h).clamp(min=.12)
    ex=dx/(bw/5.).clamp(.75,2.5)
    ey=dy/(bh/5.).clamp(.75,2.5)
    dist=ex.square()+ey.square()
    core=((dx.abs()<=.5)&(dy.abs()<=.5)).float()*valid
    near=(torch.exp(-.5*dist)*valid).detach()
    logit=output[:,0]
    p=logit.sigmoid()
    pos=F.softplus(-logit)*(1-p).square()*core
    neg=F.softplus(logit)*p.square()*(1.-core)*(1.-near)**4
    focal=(pos+neg).sum()/valid.sum().clamp(min=1.)
    correction=(output[:,1]-dx).abs()+(output[:,2]-dy).abs()
    size=(output[:,3]-(bw/3.).log()).abs()+(output[:,4]-(bh/2.).log()).abs()
    weight=(core+.25*near*(dist<3)).detach()
    return focal+((1.5*size+.9*correction)*weight).sum()/weight.sum().clamp(min=1.)


def regions(raw):
    if raw.shape!=(5,H,W) or not np.isfinite(raw).all():
        raise ValueError('Invalid detector map')
    logits=raw[0]
    peaks=cv2.dilate(logits,np.ones((3,3),np.uint8))==logits
    y,x=np.nonzero(peaks)
    proposals=[]
    for idx in np.argsort(-logits[y,x],kind='stable')[:12]:
        i,j=int(y[idx]),int(x[idx])
        logit,dx,dy,sw,sh=map(float,raw[:,i,j])
        cx=(j+.5+max(-.5,min(.5,dx)))/W
        cy=(i+.5+max(-.5,min(.5,dy)))/H
        rw=math.exp(min(4.,max(-4.,sw)))*1.5/W
        rh=math.exp(min(4.,max(-4.,sh)))/H
        confidence=1./(1.+math.exp(-min(60.,max(-60.,logit))))
        proposals.append(dict(score=confidence,box=[
            max(0.,cx-rw),max(0.,cy-rh),min(1.,cx+rw),min(1.,cy+rh)]))
    return proposals


def score(net,features,device):
    net.eval()
    batches=[]
    with torch.inference_mode():
        for start in range(0,len(features),BATCH):
            x=features[start:start+BATCH].to(device)
            y=net(x)
            # Mirror the feature map itself; this never uses later frames.
            rev=net(x.flip(2)).flip(3)
            rev[:,1]*=-1
            matrix=((y+rev)*.5).cpu().numpy()
            batches.extend(regions(m) for m in matrix)
    return batches


def validate(rows,peaks):
    if len(rows)!=len(peaks):
        raise ValueError('Incomplete validation')
    negatives=[p[0]['score'] for r,p in zip(rows,peaks) if r['t']<0]
    cutoff=max(.2,max(negatives))
    quality=[iou((r['box'],p[0]['box'])) if p[0]['score']>cutoff else 0.
             for r,p in zip(rows,peaks) if r['box']]
    return dict(threshold=cutoff,matches=sum(v>=.5 for v in quality),
                utility=sum(v+.5*(v>=.5) for v in quality))


def config(work,device):
    sources=[Path(__file__),Path(__file__).with_name('fire_vision_cache.py')]
    return dict(sources={p.name:digest(p) for p in sources},
        features=digest(work/'features.json'),optimizer='adamw',
        device=device,torch=str(torch.__version__),seed=SEED,epochs=EPOCHS)


def train(root,work,device):
    torch.set_num_threads(4)
    torch.manual_seed(SEED)
    out=work/'local'
    out.mkdir(exist_ok=True,mode=0o700)
    cfg=config(work,device)
    freeze(out/'experiment.json',cfg)
    if (out/'selected.json').is_file():
        print('training already sealed')
        return
    a,b=[frames(root,s)[1] for s in ('train','valid')]
    for key in ('site','event','digest'):
        if {r[key] for r in a}&{r[key] for r in b}:
            raise ValueError('Cross-site leakage')
    train_data=torch.from_numpy(tensor(work,'train',a))
    valid=torch.from_numpy(tensor(work,'valid',b))
    labels=np.float32([r['box'] if r['box'] else [0.]*4 for r in a])
    pos=np.array([i for i,r in enumerate(a) if r['box']])
    early=np.array([i for i,r in enumerate(a) if r['box'] and r['t']<=60])
    negatives=np.array([i for i,r in enumerate(a) if r['t']<0])
    if (len(pos),len(early),len(negatives))!=(419,80,647):
        raise ValueError('Check target dates')
    net=Detector().to(device)
    optimizer=torch.optim.AdamW(net.parameters(),lr=.001,weight_decay=.02)
    history=[]
    if (out/'restart.pt').exists():
        state=torch.load(out/'restart.pt',map_location='cpu',weights_only=True)
        if state['cfg']!=cfg:
            raise ValueError('Stale detector')
        history=state['log']
        net.load_state_dict(state['weights'])
        optimizer.load_state_dict(state['optimizer'])
    for epoch in range(len(history)+1,EPOCHS+1):
        net.train()
        torch.manual_seed(SEED+epoch)
        rng=np.random.default_rng(SEED+epoch)
        lr=.0015*min(1.,epoch/3)*(.07+.93*np.cos((epoch-1)*np.pi/(2*EPOCHS))**2)
        optimizer.param_groups[0]['lr']=float(lr)
        losses=[]
        for _ in range(40):
            selected=rng.permutation(np.r_[rng.choice(pos,10,replace=False),
                    rng.choice(early,4,replace=False),rng.choice(negatives,10,replace=False)])
            x=train_data[selected].to(device)
            target=labels[selected].copy()
            if rng.random()<.5:
                x=x.flip(2)
                target[:,[0,2]]=1.-target[:,[2,0]]
            optimizer.zero_grad(set_to_none=True)
            loss=objective(net(x),torch.from_numpy(target).to(device))
            loss.backward()
            torch.nn.utils.clip_grad_norm_(net.parameters(),8.)
            optimizer.step()
            losses.append(loss.detach())
        value=float(torch.stack(losses).mean().cpu())
        if not np.isfinite(value):
            raise ValueError('Training divergence')
        row=dict(epoch=epoch,loss=value)
        if epoch%3==0:
            row.update(validate(b,score(net,valid,device)))
            path=out/f'head-{epoch}.pt'
            torch.save(net.state_dict(),path)
            row.update(file=path.name,digest=digest(path))
        history.append(row)
        tmp=out/'restart.part'
        torch.save(dict(weights=net.state_dict(),optimizer=optimizer.state_dict(),log=history,cfg=cfg),tmp)
        os.replace(tmp,out/'restart.pt')
        print(epoch,round(value,3),row.get('matches'),flush=True)
    freeze(out/'history.json',history)
    winner=max([r for r in history if 'utility' in r],key=lambda r:r['utility'])
    freeze(out/'selected.json',winner)
    print('selection',winner['epoch'],winner['matches'],winner['threshold'])


if __name__=='__main__':
    os.umask(0o077)
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('root',type=Path)
    p.add_argument('work',type=Path)
    p.add_argument('--device',choices=['cpu','mps','cuda'],default='cpu')
    train(**vars(p.parse_args()))

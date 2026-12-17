"""Small anchor-free detector for fixed-view smoke research, trained from scratch.

Inputs are the current RGB view and a registered view roughly five minutes older.
Coordinates are normalized to the uncropped current image. No clock, incident
identifier or reference label enters the network.
"""
from __future__ import annotations

from hashlib import sha256
import math
from pathlib import Path
import cv2
import numpy as np
import torch
from torch import nn
import torch.nn.functional as F

WIDTH,HEIGHT=1024,640
STRIDE=4
SIDE=384
ANCHOR=24.
VERSION=1


def view(root, item):
    file=(root/item['file']).resolve()
    if not file.is_relative_to(root.resolve()):
        raise ValueError('Unexpected file path')
    raw=file.read_bytes()
    if sha256(raw).hexdigest()!=item['digest']:
        raise ValueError('Changed input')
    image=cv2.imdecode(np.frombuffer(raw,np.uint8),cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION)
    if image is None or list(image.shape[1::-1])!=item['size']:
        raise ValueError('Bad image size')
    return cv2.resize(image,(WIDTH,HEIGHT),interpolation=cv2.INTER_AREA)[:,:,::-1]


def read_pair(root, row):
    a,b=row['current'],row['reference']
    if (not 255<=a['stamp']-b['stamp']<=345 or a['size']!=b['size'] or
            a['digest']==b['digest'] or Path(a['file']).parent!=Path(b['file']).parent):
        raise ValueError('Missing or stale background')
    return np.concatenate([view(root,a),view(root,b)],axis=2)


def prepare(batch):
    x=batch.permute(0,3,1,2).float()
    current,old=x[:,:3],x[:,3:]
    return torch.cat((current/96.-1.4,((current-old)/18.).clamp(-4.,4.)),1)


def conv(a,b,stride=1,k=3):
    return nn.Sequential(nn.Conv2d(a,b,k,stride,padding=(k-1)//2,bias=False),
                         nn.BatchNorm2d(b),nn.SiLU())


class Block(nn.Module):
    def __init__(self,c):
        super().__init__()
        self.ops=nn.Sequential(conv(c,c),nn.Conv2d(c,c,3,padding=1,bias=False),nn.BatchNorm2d(c))

    def forward(self,x):
        return F.silu(x+self.ops(x))


class PlumeNet(nn.Module):
    def __init__(self):
        super().__init__()
        self.stem=nn.Sequential(conv(6,24,2,5),conv(24,32,2),Block(32))
        self.medium=nn.Sequential(conv(32,48,2),Block(48),Block(48))
        self.large=nn.Sequential(conv(48,80,2),Block(80),Block(80))
        self.mid=conv(128,48)
        self.fuse=nn.Sequential(conv(80,48),Block(48))
        self.center=nn.Sequential(conv(48,24),nn.Conv2d(24,1,1))
        self.shape=nn.Sequential(conv(48,32),nn.Conv2d(32,4,1))
        nn.init.constant_(self.center[-1].bias,-4.)

    def forward(self,x):
        p=self.stem(x)
        q=self.medium(p)
        r=self.large(q)
        u=self.mid(torch.cat((q,F.interpolate(r,scale_factor=2,mode='nearest')),1))
        z=self.fuse(torch.cat((p,F.interpolate(u,scale_factor=2,mode='nearest')),1))
        return torch.cat((self.center(z),self.shape(z)),1)


def crop_pair(pair, box, rng):
    # Positive crops keep the annotated center. Negative crops have no box.
    side=int(rng.choice([320,384,480,608]))
    cx=rng.integers(0,WIDTH-side+1)
    cy=rng.integers(0,HEIGHT-side+1)
    flip=rng.random()<.5
    target=np.zeros(5,np.float32)
    if box is not None:
        l,t,r,b=np.array(box)*[WIDTH,HEIGHT,WIDTH,HEIGHT]
        x,y=(l+r)/2,(t+b)/2
        cx=int(np.clip(x-rng.uniform(.09,.91)*side,0,WIDTH-side))
        cy=int(np.clip(y-rng.uniform(.09,.91)*side,0,HEIGHT-side))
        # Regress full extents, not the crop boundary.
        x=(x-cx)/side
        target[:]=[1,1-x if flip else x,(y-cy)/side,(r-l)/side,(b-t)/side]
    image=pair[cy:cy+side,cx:cx+side]
    if flip:
        image=image[:,::-1]
    resized=cv2.resize(image,(SIDE,SIDE),interpolation=cv2.INTER_LINEAR)
    # Shared color jitter preserves registered change. Very small exposure
    # shifts and background jitter model ordinary automatic camera settings.
    gain=rng.uniform(.83,1.12)
    shift=rng.uniform(-12,12)
    resized=cv2.addWeighted(resized,gain,resized,0,shift)
    if rng.random()<.4:
        dx,dy=rng.integers(-1,2,size=2)
        old=cv2.warpAffine(resized[:,:,3:],np.float32([[1,0,dx],[0,1,dy]]),
                           (SIDE,SIDE),borderMode=cv2.BORDER_REFLECT_101)
        resized[:,:,3:]=cv2.addWeighted(old,1.,old,0.,int(rng.integers(-4,5)))
    return resized,target


def loss(output, truth):
    n,c,h,w=output.shape
    valid,x,y,bw,bh=[v.reshape(n,1,1) for v in truth.unbind(1)]
    gy=torch.arange(h,device=output.device,dtype=output.dtype).view(1,h,1)+.5
    gx=torch.arange(w,device=output.device,dtype=output.dtype).view(1,1,w)+.5
    dx=x*w-gx
    dy=y*h-gy
    near=(dx.abs()<=.5)&(dy.abs()<=.5)
    target=near.float()*valid
    dist=(dx/(bw*w/6).clamp(1.,5.)).square()+(dy/(bh*h/6).clamp(1.,5.)).square()
    soft=torch.exp(-dist*.5)*valid
    logits=output[:,0]
    prob=logits.sigmoid()
    positives=F.softplus(-logits)*(1-prob).square()*target
    negatives=F.softplus(logits)*prob.square()*(1-target)*(1-soft)**4
    norm=valid.sum().clamp(min=1.)
    heat=(positives+negatives).sum()/norm
    size_x=torch.log((bw*(w*STRIDE/ANCHOR)).clamp(min=.05))
    size_y=torch.log((bh*(h*STRIDE/ANCHOR)).clamp(min=.05))
    pred=output[:,1:]
    sizes=(pred[:,2]-size_x).abs()+(pred[:,3]-size_y).abs()
    center=(pred[:,0]-dx).abs()+(pred[:,1]-dy).abs()
    weight=(target+.15*soft*(dist<=3)).detach()
    reg=((sizes*1.8+center*.4)*weight).sum()/weight.sum().clamp(min=1.)
    return heat+reg


def best(output):
    """One highest-scoring center per frame, before applying a review cutoff."""
    n,_,h,w=output.shape
    flat=output.flatten(2)
    ids=flat[:,0].argmax(1)
    values=flat.gather(2,ids[:,None,None].expand(-1,5,1))[:,:,0].detach().cpu().tolist()
    for idx,(logit,dx,dy,sw,sh) in zip(ids.cpu().tolist(),values,strict=True):
        if not all(math.isfinite(x) for x in (logit,dx,dy,sw,sh)):
            raise ValueError('Non-finite detector output')
        x=(idx%w+.5+max(-.5,min(.5,dx)))/w
        y=(idx//w+.5+max(-.5,min(.5,dy)))/h
        rw=math.exp(max(-4.,min(4.,sw)))*ANCHOR/(2*w*STRIDE)
        rh=math.exp(max(-4.,min(4.,sh)))*ANCHOR/(2*h*STRIDE)
        yield dict(score=1/(1+math.exp(max(-60,min(60,-logit)))),
                   box=[max(0,x-rw),max(0,y-rh),min(1,x+rw),min(1,y+rh)])

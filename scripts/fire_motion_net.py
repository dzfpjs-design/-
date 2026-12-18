"""Trainable temporal comparison of five successive changes at each camera position."""
import cv2
import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

from scripts import fire_motion_frames as clips, fire_plume_model as head

SIDE=256
SAMPLES=24


def conv(a,b,stride=1):
    return nn.Sequential(nn.Conv2d(a,b,3,stride,1,bias=False),nn.BatchNorm2d(b),nn.SiLU())


class Motion(nn.Module):
    """Shared innovation encoder, past-only summary, newest changes and local context."""
    def __init__(self):
        super().__init__()
        self.time = nn.Sequential(conv(2,8,2),conv(8,12,2))
        self.context = nn.Sequential(conv(2,8,2),conv(8,12,2))
        self.fuse = nn.Sequential(conv(72,40),conv(40,40))
        self.coarse = nn.Sequential(conv(40,56,2),conv(56,56))
        self.wide = nn.Sequential(conv(56,80,2),conv(80,80),conv(80,80))
        self.back8 = nn.Conv2d(80,56,1)
        self.back4 = nn.Conv2d(56,40,1)
        self.out = nn.Sequential(conv(40,32),nn.Conv2d(32,5,1))
        with torch.no_grad():
            self.out[-1].bias.copy_(torch.tensor([-4.,0.,0.,0.,0.]))

    def forward(self,x):
        b,c,h,w=x.shape
        if c!=clips.C or h%16 or w%16:
            raise ValueError('Expected an aligned six-image clip')
        t = self.time(x[:,:10].contiguous().reshape(b*5,2,h,w)).reshape(b,5,12,h//4,w//4)
        old = t[:,:3].mean(1)
        recent,now = t[:,3],t[:,4]
        peak = t[:,:4].amax(1)
        background = self.context(x[:,10:].contiguous())
        y = self.fuse(torch.cat([now,recent,old,now-peak,recent-old,background],1))
        z = self.coarse(y)
        z = z + F.interpolate(self.back8(self.wide(z)),scale_factor=2)
        return self.out(y+F.interpolate(self.back4(z),scale_factor=2))


def tensor(images,device):
    x=torch.from_numpy(images).to(device=device,dtype=torch.float32).permute(0,3,1,2)
    return (x-128.)/28.


def crop(image,box,rng):
    """Resize and flip all time steps together. Keep a variable margin around the center."""
    side = int(rng.choice([176,224,256,256,288,352]))
    label=np.zeros(4,np.float32)
    if box is not None:
        raw=np.asarray(box,dtype=np.float32)*[clips.W,clips.H,clips.W,clips.H]
        side=max(side,min(clips.H,int(1.3*max(raw[2:]-raw[:2]))))
        target=(raw[:2]+raw[2:])/2
        x,y=np.clip(np.rint(target-rng.uniform(.14,.86,2)*side),0,
                    [clips.W-side,clips.H-side]).astype(int)
        label[:]=np.clip((raw-[x,y,x,y])*SIDE/side,0,SIDE)
    else:
        x=rng.integers(0,clips.W-side+1)
        y=rng.integers(0,clips.H-side+1)
    img=cv2.resize(image[y:y+side,x:x+side],(SIDE,SIDE),interpolation=cv2.INTER_LINEAR)
    if rng.random()<.5:
        img=img[:,::-1].copy()
        if box is not None:
            label[[0,2]]=SIDE-label[[2,0]]
    gain=float(rng.uniform(.64,1.37))
    img=cv2.addWeighted(img,gain,img,0.,128.*(1.-gain))
    return img,label


def inject(background,foreground,box,rng):
    """Transfer a real onset change, not the whole scene, onto another pre-onset view."""
    a,b,c,d=box
    w,h=max(4,c-a),max(4,d-b)
    x,y=(a+c)/2,(b+d)/2
    u=(np.arange(SIDE,dtype='f')+.5-x)/(w*.65)
    v=(np.arange(SIDE,dtype='f')+.5-y)/(h*.65)
    alpha=np.exp(-u[None,:]**2-v[:,None]**2)*rng.uniform(.6,1.3)
    # Last two innovations only, keep the entire negative's earlier history and static view.
    signal=foreground[:,:,6:10].astype('f')-128
    background[:,:,6:10]=np.clip(background[:,:,6:10]+alpha[:,:,None]*signal,0,255)
    return background


class Draw:
    def __init__(self,items):
        self.early=[r for r in items if r[1] is not None and r[2]<=60]
        self.later=[r for r in items if r[1] is not None and r[2]>60]
        self.controls=[r for r in items if r[1] is None]
        if not all((self.early,self.later,self.controls)):
            raise ValueError('Missing training class')

    def batch(self,seed):
        rng=np.random.default_rng(seed)
        def one(collection):
            r=collection[rng.integers(len(collection))]
            return crop(r[0],r[1],rng)
        inputs,labels=[],[]
        for i in range(SAMPLES):
            img,box=one(self.early if i<9 else self.later if i<12 else self.controls)
            if i<3:
                background,_=one(self.controls)
                img=inject(background,img,box,rng)
            inputs.append(img)
            labels.append(box)
        return np.stack(inputs),np.stack(labels)


def loss(pred,truth):
    # Dense focal localization, plus pressure on the hardest off-target response per crop.
    primary=head.objective(pred,truth)
    n,_,h,w=pred.shape
    x,y=[torch.arange(k,dtype=pred.dtype,device=pred.device)*4+2 for k in (w,h)]
    a,b,c,d=truth[:,:,None,None].unbind(1)
    inside=((x>=a-6)&(x<=c+6)&(y[:,None]>=b-6)&(y[:,None]<=d+6)&(a<c)&(b<d))
    hard=pred[:,0].masked_fill(inside,-40.).reshape(n,-1).amax(1)
    return primary+.20*F.softplus(hard+1.).mean()

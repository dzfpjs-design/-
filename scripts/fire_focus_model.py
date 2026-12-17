"""Small second-stage classifier and local box refinement on native-resolution patches."""
import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

from scripts.fire_focus_crops import C, S, scale, region
from scripts.fire_onset import require
from scripts.fire_plume_model import stage


class Focus(nn.Module):
    def __init__(self):
        super().__init__()
        self.body=nn.Sequential(stage(C,16,1),stage(16,24,2),stage(24,40,2),
                                stage(40,64,2),nn.Conv2d(64,16,1),nn.SiLU())
        self.head=nn.Sequential(nn.Flatten(),nn.Dropout(.18),nn.Linear(16*7*7,96),
                                nn.SiLU(),nn.Linear(96,5))

    def forward(self, x):
        return self.head(self.body(x))


def transform(y):
    center=.5+y[:,1:3]*.10
    radius=.10*torch.exp(y[:,3:].clamp(-3,2))
    return torch.cat((center-radius,center+radius),dim=1)


def objective(y,target):
    presence=target[:,2]>target[:,0]
    p=y[:,0]
    focal=F.binary_cross_entropy_with_logits(p,presence.float(),reduction="none")
    a,b=transform(y).chunk(2,dim=1)
    left,right=target.chunk(2,dim=1)
    overlap=(torch.minimum(b,right)-torch.maximum(a,left)).clamp_min(0).prod(1)
    union=(b-a).prod(1)+(right-left).prod(1)-overlap
    enclosing=(torch.maximum(b,right)-torch.minimum(a,left)).prod(1).clamp_min(1e-6)
    giou=overlap/union.clamp_min(1e-6)-(enclosing-union)/enclosing
    delta=((a+b-left-right)*.5).abs().sum(1)
    shape=((b-a).clamp_min(.01).log()-(right-left).clamp_min(.01).log()).abs().sum(1)
    detection=(focal*(1.-torch.exp(-focal))).mean()
    return detection*2+((1.-giou+2*delta+.22*shape)*presence.float()).sum()/presence.sum().clamp_min(1)


def tensor(batch,device):
    return (torch.from_numpy(batch).to(device,dtype=torch.float32).permute(0,3,1,2)-128)/42


def augment(x,y,rng):
    # A single geometry is applied to every temporal channel and its box.
    count=len(y)
    v=torch.from_numpy(rng.random((count,4),dtype=np.float32)).to(x.device)
    flip=v[:,0]>.5
    x=torch.where(flip[:,None,None,None],x.flip(3),x)
    mask=flip & (y[:,2]>y[:,0])
    y=torch.where(mask[:,None],torch.stack([1-y[:,2],y[:,1],1-y[:,0],y[:,3]],1),y)
    x[:,:3]=x[:,:3]*(.7+v[:,1:2,None,None]*.55)+(v[:,2:3,None,None]-.5)*1.35
    x[:,3:]=x[:,3:]*(.6+v[:,3:4,None,None]*.9)
    return x,y


def proposal_label(peak,box):
    if not box:
        return [0.]*4
    patch=scale(box,region(peak["box"]))
    a,b,c,d=patch
    u,v=abs((a+c)/2-.5),abs((b+d)/2-.5)
    if max(u,v)<=.235 and max(c-a,d-b)<1.35:
        return patch
    if a<1 and c>0 and b<1 and d>0:
        return None
    return [0.]*4


@torch.inference_mode()
def infer(net,data,device):
    net.eval()
    batch=[]
    for start in range(0,len(data),256):
        raw=net(tensor(data[start:start+256],device))
        batch.append(torch.cat((raw[:,:1],transform(raw)),1).cpu().numpy())
    if not batch:
        return []
    values=np.concatenate(batch)
    require(np.isfinite(values).all(), "Invalid local response")
    return values.tolist()


def merge(peak,prediction):
    box=scale(prediction[1:],region(peak["box"]),inverse=True)
    if box[2]<=box[0] or box[3]<=box[1]:
        return None
    return dict(score=peak["score"]+.8*prediction[0],raw=peak["score"],
                local=prediction[0],box=box,original=peak["box"])

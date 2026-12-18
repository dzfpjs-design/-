"""Localize a new plume within a calibrated patch, including off-centre detections."""
import numpy as np
import torch
from torch import nn
import torch.nn.functional as F

from scripts.fire_onset import require


def block(a,b,s=1):
    return nn.Sequential(nn.Conv2d(a,b,3,s,1,bias=False),nn.BatchNorm2d(b),nn.SiLU())


def channels(frames):
    x = frames.float()
    current,recent,middle,old = x.split(1,dim=1)
    def diff(value):
        value = value-value.mean(dim=(2,3),keepdim=True)
        return (value/18.).clamp(-4.,4.)
    def high(value):
        return (value-F.avg_pool2d(value,5,1,2,count_include_pad=False))/10.
    earlier = (middle+old)*.5
    detail = high(current)
    return torch.cat(((current-125.)/75.,detail.clamp(-4.,4.),diff(current-recent),
                      diff(current-earlier),diff(recent-earlier),diff(middle-old),
                      (high(earlier).abs()-detail.abs()).clamp(-4.,4.)),dim=1)


class Finder(nn.Module):
    def __init__(self):
        super().__init__()
        self.stem = nn.Sequential(block(7,16,2),block(16,24,2),block(24,24),
                                  block(24,40,2),block(40,40))
        self.context = nn.Sequential(block(40,64,2),block(64,64),block(64,64))
        self.head = nn.Sequential(block(104,48),block(48,32),nn.Conv2d(32,5,1))

    def forward(self,frames):
        near = self.stem(channels(frames))
        far = F.interpolate(self.context(near),scale_factor=2.,mode='bilinear',align_corners=False)
        return self.head(torch.cat([near,far],dim=1))


def objective(out,labels):
    """Joint center, offset and log-size regression. Empty targets are background crops."""
    h,w = out.shape[2:]
    prob,dx,dy,lw,lh = out.unbind(dim=1)
    tx,ty,a,b = [k[:,None,None] for k in labels.unbind(dim=1)]
    pos = (a>0).float()
    x = (torch.arange(w,device=out.device)+.5)/w
    y = (torch.arange(h,device=out.device)[:,None]+.5)/h
    rx = (tx-x)/a.clamp_min(.035)
    ry = (ty-y)/b.clamp_min(.035)
    sigma = (.16*a).clamp_min(.024),(.16*b).clamp_min(.024)
    heat = torch.exp(-.5*(((tx-x)/sigma[0])**2+((ty-y)/sigma[1])**2))*pos
    weights = heat/heat.sum(dim=(1,2),keepdim=True).clamp_min(.001)
    foreground = (weights*F.softplus(-prob)).sum(dim=(1,2))
    negative = (F.softplus(prob)*torch.sigmoid(prob).square()*(1.-heat)**4).flatten(1)
    background = negative.mean(1)*3.+negative.topk(4,dim=1).values.mean(1)
    def huber(pred,target):
        return F.smooth_l1_loss(pred,target.expand_as(pred),beta=.16,reduction='none')
    offsets = huber(dx,rx)+huber(dy,ry)
    sizes = huber(lw,(a.clamp_min(.01)*5.).log())+huber(lh,(b.clamp_min(.01)*5.).log())
    box = (weights*(3.*offsets+sizes)).sum(dim=(1,2))
    return (foreground+background+box).mean()


def decode(out):
    """One location per candidate. The model has no access to the detector confidence."""
    require(out.ndim==4 and out.shape[1]==5 and np.isfinite(out).all(),'Invalid plume result')
    n,_,h,w = out.shape
    i = np.arange(n)
    peak = out[:,0].reshape(n,h*w).argmax(1)
    y,x = np.divmod(peak,w)
    score,dx,dy,lw,lh = out[i,:,y,x].T
    width,height = [np.exp(np.clip(s,-3.,1.6))*.2 for s in (lw,lh)]
    cx = (x+.5)/w+dx.clip(-.5,.5)*width
    cy = (y+.5)/h+dy.clip(-.5,.5)*height
    return np.stack([score,cx,cy,width,height],axis=1)


def location(region,prediction):
    x,y,w,h = region
    _,cx,cy,a,b = prediction
    box = np.clip([x+(cx-a/2)*w,y+(cy-b/2)*h,x+(cx+a/2)*w,y+(cy+b/2)*h],0.,1.)
    return box.tolist() if box[2]>box[0] and box[3]>box[1] else None

"""Predict plume centers and extents directly from local temporal differences."""
import math
import cv2
import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

from scripts.fire_plume_inputs import H, W, C


STEP = 4
SIDE = 320
ANCHOR = 8.


def stage(before, width, depth):
    layers = []
    for i in range(depth):
        layers += [nn.Conv2d(before if i==0 else width,width,3,2 if i==0 else 1,1,bias=False),
                   nn.BatchNorm2d(width),nn.SiLU()]
    return nn.Sequential(*layers)


class Head(nn.Module):
    """One shared, fully convolutional network. No camera IDs, time or old scores."""
    def __init__(self):
        super().__init__()
        self.s2 = stage(C,16,1)
        self.s4 = stage(16,32,2)
        self.s8 = stage(32,48,2)
        self.s16 = stage(48,64,2)
        self.s32 = stage(64,96,2)
        self.up16 = nn.Conv2d(96,64,1)
        self.up8 = nn.Conv2d(64,48,1)
        self.up4 = nn.Conv2d(48,32,1)
        self.fuse = nn.Sequential(nn.Conv2d(32,48,3,padding=1,bias=False),
            nn.BatchNorm2d(48),nn.SiLU(),nn.Conv2d(48,32,3,padding=1,bias=False),
            nn.BatchNorm2d(32),nn.SiLU(),nn.Conv2d(32,5,1))
        with torch.no_grad():
            self.fuse[-1].bias.copy_(torch.tensor([-4.,0.,0.,0.,0.]))

    def forward(self, x):
        a = self.s4(self.s2(x))
        b = self.s8(a)
        c = self.s16(b)
        d = self.s32(c)
        c = c+F.interpolate(self.up16(d),scale_factor=2)
        b = b+F.interpolate(self.up8(c),scale_factor=2)
        a = a+F.interpolate(self.up4(b),scale_factor=2)
        return self.fuse(a)


def prepare(bhwc, device):
    x = torch.from_numpy(bhwc).to(device,non_blocking=True).permute(0,3,1,2).float()
    scale = torch.tensor([64.,64.,64.,32.,32.,32.,32.,32.,32.,32.,32.,32.],
                         device=device)[None,:,None,None]
    return ((x-128.)/scale).contiguous()


def crop(image, box, rng):
    if box is not None:
        p = np.array(box)*[W,H,W,H]
        extent = max(p[2]-p[0],p[3]-p[1])
        side = min(H,int(max(1.25*extent,rng.uniform(192,448))))
        x,y = [rng.integers(max(0,math.ceil(b-side)),min(int(a),end-side)+1)
               for a,b,end in zip(p[:2],p[2:],(W,H))]
        label = (p-[x,y,x,y])*(SIDE/side)
    else:
        side = int(rng.uniform(200,481))
        x,y = rng.integers(W-side+1),rng.integers(H-side+1)
        label = np.zeros(4)
    im = cv2.resize(image[y:y+side,x:x+side],(SIDE,SIDE),interpolation=cv2.INTER_LINEAR)
    if rng.random()<.5:
        im = im[:,::-1].copy()
        if box is not None:
            label[[0,2]] = SIDE-label[[2,0]]
    # Appearance and change channels get separate gains. A single crop keeps
    # the same transformation at every pixel, including the plume boundary.
    gain = rng.uniform(.67,1.26)
    im = cv2.addWeighted(im,gain,im,0,128*(1-gain))
    shift = int(rng.integers(-17,18))
    im[:,:,:3] = cv2.add(im[:,:,:3],(shift,shift,shift,0))
    return im,label


def objective(output, truth):
    # Pool regression loss per image, so a large late plume cannot dominate
    # a distant plume that occupies only one cell.
    heat,dx,dy,lw,lh = output.unbind(1)
    x,y = [torch.arange(n,device=output.device,dtype=output.dtype)+.5 for n in (heat.shape[2],heat.shape[1])]
    x,y = x[None,None,:],y[None,:,None]
    left,top,right,bottom = (truth[:,:,None,None]/STEP).unbind(1)
    valid = (right>left)&(bottom>top)
    w,h = (right-left).clamp_min(1.),(bottom-top).clamp_min(1.)
    cx,cy = (left+right)/2,(top+bottom)/2
    rx,ry = (cx-x)/w,(cy-y)/h
    # A single peak plus a soft margin around the marked center. The network
    # can predict a sub-cell offset even on very small plumes.
    peak = ((x-.5==cx.floor())&(y-.5==cy.floor())&valid).float()
    distance = ((cx-x)/(.9+.20*w)).square()+((cy-y)/(.9+.20*h)).square()
    ignore = torch.exp(-.5*distance)*valid.float()
    probability = heat.sigmoid()
    pos = F.softplus(-heat)*(1.-probability).square()*peak
    neg = F.softplus(heat)*probability.square()*(1.-ignore).pow(4)
    classification = (pos+neg).sum() / valid.float().sum().clamp_min(1.)
    near = torch.maximum(peak,torch.exp(-distance*2)*valid.float())
    weight = near / near.sum(dim=(1,2),keepdim=True).clamp_min(1.)
    loc = (2*(dx-rx).abs()+2*(dy-ry).abs()+
           (lw-torch.log(w/ANCHOR)).abs()+(lh-torch.log(h/ANCHOR)).abs())
    return classification+1.35*(loc*weight).sum()/valid.float().sum().clamp_min(1.)


def peaks(output):
    """Decode only the highest activation of the whole image."""
    batch,_,height,width = output.shape
    idx = output[:,0].flatten(1).argmax(1)
    flat = output.flatten(2)
    values = flat.gather(2,idx[:,None,None].expand(batch,5,1)).squeeze(-1)
    values = values.detach().cpu().numpy()
    result = []
    for loc,(logit,dx,dy,lw,lh) in zip(idx.detach().cpu().tolist(),values.tolist()):
        if not all(map(math.isfinite,(logit,dx,dy,lw,lh))):
            raise ValueError('Invalid prediction')
        w = ANCHOR*math.exp(min(4,max(-3,lw)))
        h = ANCHOR*math.exp(min(4,max(-3,lh)))
        x = loc%width+.5+dx*w
        y = loc//width+.5+dy*h
        box = [max(0.,(x-w*.5)/width),max(0.,(y-h*.5)/height),
               min(1.,(x+w*.5)/width),min(1.,(y+h*.5)/height)]
        if box[0]>=box[2] or box[1]>=box[3]:
            raise ValueError('Invalid extent')
        result.append(dict(score=logit,box=box))
    return result

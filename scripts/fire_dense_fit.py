"""Fit a center heat map without conditioning positive labels on an existing detection."""
from pathlib import Path
from time import monotonic
import argparse
import io
import json
import os

import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

from scripts import fire_dense_field as field, fire_feature_maps as maps

SIDE=80
EPOCHS=24
SEED=31875
BATCH=24


def network(channels):
    layers=[]
    for k,d in enumerate((1,1,2,1)):
        cin=channels if k==0 else 24
        layers.extend([nn.Conv2d(cin,24,3,padding=d,dilation=d,bias=False),
                       nn.BatchNorm2d(24),nn.SiLU()])
    final=nn.Conv2d(24,5,1)
    nn.init.constant_(final.bias,0.)
    final.bias.data[0]=-4.
    return nn.Sequential(*layers,final)


def encode(geo,box):
    x,y,w,h=geo
    if box is None:
        return None
    l,t,r,b=box
    if not (0<=l<r<=1 and 0<=t<b<=1):
        raise ValueError('Empty label')
    return np.array([x+.5*w*(l+r),y+.5*h*(t+b),w*(r-l),h*(b-t)],dtype=np.float32)/field.STEP


def sample(row,rng):
    key,maps_,geo,seconds,box=row
    x,y,w,h=geo
    points=encode(geo,box)
    def origin(center):
        if center is None:
            return rng.integers(0,field.DIM-SIDE+1)
        return int(np.clip(np.floor(center)-rng.integers(12,SIDE-12),0,field.DIM-SIDE))
    col=origin(None if points is None else points[0])
    line=origin(None if points is None else points[1])
    tile=maps_[:,line:line+SIDE,col:col+SIDE]
    mask=((np.arange(SIDE)+.5+line)[:,None]*field.STEP>=y)&((np.arange(SIDE)+.5+line)[:,None]*field.STEP<y+h)
    mask=mask & (((np.arange(SIDE)+.5+col)*field.STEP>=x)&((np.arange(SIDE)+.5+col)*field.STEP<x+w))
    target=np.zeros((6,SIDE,SIDE),dtype='f')
    target[0]=mask
    if points is not None:
        cx,cy,a,b=points
        px,py=cx-col,cy-line
        ix,iy=int(px),int(py)
        if not 0<=ix<SIDE or not 0<=iy<SIDE:
            raise ValueError('Lost target in crop')
        dx,dy=np.arange(SIDE)-ix,np.arange(SIDE)-iy
        target[1]=np.exp(-.5*((dx/max(1.,a*.22))**2+(dy[:,None]/max(1.,b*.22))**2))
        target[0,iy,ix]=1
        target[2:,iy,ix]=[px-ix,py-iy,np.log(a/6),np.log(b/6)]
    if rng.random()<.5:
        tile=tile[:,:,::-1].copy()
        tile[38]*=-1  # P3 horizontal displacement in the original detector's box
        target=target[:,:,::-1].copy()
        if points is not None:
            target[2,iy,SIDE-ix-1]=1-target[2,iy,SIDE-ix-1]
    return tile,target


def loss(out,truth):
    mask,heat=truth[:,0],truth[:,1]
    yes=(heat>=.99999).float()
    logits=out[:,0]
    p=logits.sigmoid()
    neg=(1-heat).pow(4)*mask*p.square()*F.softplus(logits)
    pos=yes*(1-p).square()*F.softplus(-logits)
    reg=torch.cat((out[:,1:3].sigmoid(),out[:,3:]),dim=1)
    offsets=F.smooth_l1_loss(reg,truth[:,2:],beta=.3,reduction='none')
    return (pos+neg+1.5*yes*offsets.sum(1)).sum()/yes.sum().clamp_min(1)


def normalized(x,mean,scale):
    return ((x.float()-mean[None,:,None,None])/scale[None,:,None,None]).clamp(-6,6)


def boxes(y,geo):
    """Select by heat only, then decode normalized image coordinates."""
    x0,y0,w,h=geo
    axis=(np.arange(field.DIM)+.5)*field.STEP
    valid=((axis>=x0)&(axis<x0+w))[None,:]&((axis>=y0)&(axis<y0+h))[:,None]
    if not np.isfinite(y).all() or not valid.any():
        raise ValueError('Bad output geometry')
    scores=np.where(valid,y[0],-np.inf)
    yy,xx=np.unravel_index(scores.argmax(),scores.shape)
    s,dx,dy,a,b=y[:,yy,xx].astype(np.float64)
    cx,cy=(np.array([xx,yy])+1/(1+np.exp(-np.clip([dx,dy],-8,8))))*field.STEP
    rw,rh=3*np.exp(np.clip([a,b],-3,3))*field.STEP
    xy=np.array([(cx-rw-x0)/w,(cy-rh-y0)/h,(cx+rw-x0)/w,(cy+rh-y0)/h]).clip(0,1)
    if xy[0]>=xy[2] or xy[1]>=xy[3]:
        return dict(score=float(s),box=None)
    return dict(score=float(s),box=xy.tolist())


@torch.no_grad()
def infer(trained,items,device):
    net,mean,scale=trained
    net.eval()
    chunk=[]
    def flush(batch):
        x=torch.from_numpy(np.stack([t[1] for t in batch])).to(device)
        pred=net(normalized(x,mean,scale)).cpu().numpy()
        for y,item in zip(pred,batch,strict=True):
            yield item[0],boxes(y,item[2])
    for item in items:
        chunk.append(item)
        if len(chunk)==12:
            yield from flush(chunk)
            chunk.clear()
    if chunk:
        yield from flush(chunk)


def train(root,device):
    torch.set_num_threads(3)
    dest=root/field.DIRECTORY/field.RESULT/'fit'
    torch.manual_seed(SEED)
    rng=np.random.default_rng(SEED)
    plan=maps.seal(dest/'plan.json',dict(sources={name:field.identity(root,name) for name in ('train','learn')},
        code=[maps.digest(Path(p).read_bytes()) for p in (__file__,field.__file__)],
        epochs=EPOCHS,side=SIDE,seed=SEED,env=[str(torch.__version__),np.__version__,device]))
    print('plan',plan,flush=True)
    norm=field.normalize(field.development(root,'learn'))
    mean,scale=[torch.from_numpy(t).to(device) for t in norm]
    rows=field.development(root,'train')
    pools=[[],[],[]]
    for i,entry in enumerate(rows):
        if entry[4] is None:
            pools[2].append(i)
        elif 0<=entry[3]<=60:
            pools[0].append(i)
        else:
            pools[1].append(i)
    print('strata',list(map(len,pools)),flush=True)
    if list(map(len,pools))!=[80,268,1582]:
        raise ValueError('Missing training cases')
    net=network(len(mean)).to(device)
    opt=torch.optim.AdamW(net.parameters(),lr=.0025,weight_decay=.02)
    sched=torch.optim.lr_scheduler.CosineAnnealingLR(opt,EPOCHS)
    start=0
    for epoch in range(1,EPOCHS+1):
        marker=dest/f'{epoch:02}.json'
        if not marker.exists():
            break
        rec=json.loads(marker.read_bytes())
        if rec['plan']!=plan:
            raise ValueError('Changed plan')
        raw=maps.checked(marker.with_suffix('.pt'),rec['sha'])
        start=epoch
    if start:
        state=torch.load(io.BytesIO(raw),map_location='cpu',weights_only=True)
        net.load_state_dict(state['net'])
        opt.load_state_dict(state['opt'])
        sched.load_state_dict(state['sched'])
        rng.bit_generator.state=state['rng']
        print('restored',start,flush=True)
    for epoch in range(start+1,EPOCHS+1):
        begin=monotonic()
        total=[]
        indices=np.concatenate((rng.permutation(pools[0]),rng.permutation(pools[0]),
                                rng.permutation(pools[0]),rng.permutation(pools[0])))
        others=np.tile(rng.permutation(pools[1]),2)
        controls=rng.choice(pools[2],640,replace=False)
        net.train()
        for i in range(0,len(indices),8):
            picks=np.r_[indices[i:i+8],others[i:i+8],controls[2*i:2*i+8]]
            x,y=zip(*(sample(rows[j],rng) for j in picks),strict=True)
            x=normalized(torch.from_numpy(np.stack(x)).to(device),mean,scale)
            y=torch.from_numpy(np.stack(y)).to(device)
            opt.zero_grad(set_to_none=True)
            err=loss(net(x),y)
            err.backward()
            nn.utils.clip_grad_norm_(net.parameters(),max_norm=5)
            opt.step()
            total.append(err.detach())
        sched.step()
        avg=float(torch.stack(total).mean().item())
        if not np.isfinite(avg):
            raise ValueError('Nonfinite training loss')
        stream=io.BytesIO()
        torch.save(dict(net=net.state_dict(),opt=opt.state_dict(),sched=sched.state_dict(),
                        rng=rng.bit_generator.state,mean=mean,scale=scale),stream)
        sha=maps.store(dest/f'{epoch:02}.pt',stream.getvalue())
        maps.seal(dest/f'{epoch:02}.json',dict(plan=plan,sha=sha,loss=avg))
        print(epoch,round(avg,4),round(monotonic()-begin,1),flush=True)


def load(folder,epoch,device):
    info=json.loads((folder/f'{epoch:02}.json').read_bytes())
    maps.checked(folder/'plan.json',info['plan'])
    data=maps.checked(folder/f'{epoch:02}.pt',info['sha'])
    obj=torch.load(io.BytesIO(data),map_location='cpu',weights_only=True)
    net=network(len(obj['mean']))
    net.load_state_dict(obj['net'])
    return net.to(device).eval(),obj['mean'].to(device),obj['scale'].to(device)


if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('--device',choices=('cpu','mps'),default='mps')
    args=parser.parse_args()
    train(args.root,args.device)

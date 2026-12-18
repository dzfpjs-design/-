"""Learn early plume positions from native image patches with and without preceding observations."""
import argparse
from collections import Counter
import math
import os
from pathlib import Path

import cv2
import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

from scripts import fire_native_windows as camera, fire_motion_train as fitting
from scripts.fire_onset import read,fingerprint,require
from scripts.fire_onset_rank import iou

PINS={'train':'40772195df1299403145cf821ec16078ac585c7bda258babab573f91155b1f75',
      'valid':'b435daef1e3d059867461f4f31280194ce90bcb39277d3ca56d7beda78df4ce3',
      'ridge':'2d38db9dbf91a41673cd4612cb9ea50cfe240029bc036c8e50203dedc6786764'}
HOLD=('bh','syp')
METHODS=('static','sequence')
SEED=46219
EPOCHS=24
STEPS=30


def holdout(tags):
    blocked={r['event'] for r in tags if r['site'] in HOLD}
    return {r['digest']:('calibration' if r['site'] in HOLD else
                         'exclude' if r['event'] in blocked else 'train') for r in tags}


def datasets(root):
    result={'train':[],'calibration':[]}
    for part in camera.DEV:
        tags=[] if part=='ridge' else camera.clips.maps.manifest(root,part,True)
        side=holdout(tags) if part=='train' else {}
        lookup={r['digest']:r for r in tags}
        usable=fitting.prior.eligible(tags) if tags else None
        for item,images in camera.loaded(root,part,PINS[part]):
            k=item['key']
            zone=side.get(k,'calibration')
            if zone=='exclude' or (usable is not None and k not in usable):
                continue
            result[zone].append((lookup.get(k,{}),item,images))
    return result


def coordinates(region,box):
    x,y,w,h=region
    l,t,r,b=box
    dx=((l+r)/2-x)/w-.5
    dy=((t+b)/2-y)/h-.5
    width=(r-l)/w
    height=(b-t)/h
    if max(abs(dx),abs(dy))>.3 or max(width,height)>1.15 or min(width,height)<.035:
        return None
    return np.float32([dx*4,dy*4,math.log(width*4),math.log(height*4)])


def scaled(region,offset):
    x,y,w,h=region
    a,b,c,d=offset
    cx,cy=x+w*(.5+min(max(a/4,-.3),.3)),y+h*(.5+min(max(b/4,-.3),.3))
    u=w*math.exp(min(1.5,max(-2,c)))/8
    v=h*math.exp(min(1.5,max(-2,d)))/8
    if not 0<cx<1 or not 0<cy<1:
        return None
    return [max(0.,cx-u),max(0.,cy-v),min(1.,cx+u),min(1.,cy+v)]


def pools(samples):
    early,later,distractor,other=[],[],[],[]
    for tag,row,pixels in samples:
        for meta,arr in zip(row['regions'],pixels,strict=True):
            if not tag.get('box'):
                # Only observations before the event can supply hard negatives.
                require(tag['t']<0,'Missing truth')
                group=distractor if meta['method']=='detector' and meta['score']>=.03 else other
                group.append((arr,np.zeros(4,np.float32)))
            else:
                target=coordinates(meta['rect'],tag['box'])
                if target is not None:
                    (early if tag['t']<=60 else later).append((arr,target))
    return early,later,distractor,other


def batch(groups,rng):
    pixels=[]
    labels=[]
    for entries,count in zip(groups,(12,12,20,20),strict=True):
        for i in rng.integers(0,len(entries),count):
            a,t=entries[i]
            if rng.random()>.5:
                a=a[:,:,::-1]
                t=t*np.float32([-1,1,1,1])
            dy,dx=map(int,rng.integers(-5,6,2))
            pixels.append(a[:,6+dy:90+dy,6+dx:90+dx])
            labels.append(t+np.float32([-dx/24,-dy/24,0,0]))
    return np.stack(pixels),np.stack(labels)


class Native(nn.Module):
    def __init__(self,method):
        super().__init__()
        self.method=method
        def layer(c,d,s=1):
            return nn.Sequential(nn.Conv2d(c,d,3,s,1,bias=False),nn.BatchNorm2d(d),nn.SiLU())
        self.encoder=nn.Sequential(layer(8,16,2),layer(16,24,2),layer(24,24),layer(24,36,2),
                                   layer(36,36),layer(36,48,2),layer(48,48))
        self.head=nn.Sequential(nn.Flatten(),nn.Linear(48*6*6,80),nn.SiLU(),nn.Linear(80,5))

    def forward(self,x):
        z=x[:,:1]
        detail=(z-F.avg_pool2d(z,7,1,3,count_include_pad=False))/18
        raw=(z-120)/65
        gap=z-x[:,1:]
        if self.method=='static':
            gap=torch.zeros_like(gap)
        gap=gap-gap.mean((2,3),keepdim=True)
        recent=gap[:,:2].mean(1,keepdim=True)
        earlier=gap[:,2:].mean(1,keepdim=True)
        texture=torch.cat((raw,detail,gap/10,(earlier-recent)/10),1)
        return self.head(self.encoder(texture.clamp(-5,5)))


def tensor(arr,device):
    return torch.from_numpy(arr).to(device=device,dtype=torch.float32)


def plan(root):
    return dict(inputs=PINS,held=list(HOLD),torch=str(torch.__version__),seed=SEED,device='mps',
                epochs=EPOCHS,steps=STEPS,methods=list(METHODS),dates=fitting.rank.boundaries(root),
                code=[fingerprint(Path(file).read_bytes()) for file in
                      (__file__,camera.__file__,fitting.__file__,fitting.prior.__file__)])


def restore(folder,record,pin,method):
    require(record['recipe']==pin and record['method']==method,'Different native model protocol')
    val=fitting.restore(folder/record['data'],record['sha'])
    require(val['recipe']==pin and val['method']==method and val['epoch']==record['epoch'],'Wrong weights')
    return val


def train(root,method,groups,pin):
    folder=root/camera.HOME/method
    folder.mkdir(parents=True,exist_ok=True)
    torch.manual_seed(SEED)
    net=Native(method).to('mps')
    optim=torch.optim.AdamW(net.parameters(),lr=.001,weight_decay=.004)
    start=0
    for epoch in range(EPOCHS,0,-1):
        path=folder/(str(epoch)+'.json')
        if path.exists():
            record=read(path)
            val=restore(folder,record,pin,method)
            require(val['epoch']==epoch,'Wrong checkpoint')
            net.load_state_dict(val['state'])
            optim.load_state_dict(val['optimizer'])
            start=epoch
            break
    for epoch in range(start+1,EPOCHS+1):
        lr=.0015*min(1.,epoch/3)*(.05+.95*math.cos((epoch-1)*math.pi/(2*EPOCHS))**2)
        for group in optim.param_groups:
            group['lr']=lr
        rng=np.random.default_rng(SEED+epoch)
        total=0
        net.train()
        for step in range(STEPS):
            arr,labels=batch(groups,rng)
            x=tensor(arr,'mps')
            target=tensor(labels[:24],'mps')
            y=net(x)
            c=y[:,0]
            classification=F.softplus(-c[:24]).mean()+F.softplus(c[24:]).mean()
            location=F.smooth_l1_loss(y[:24,1:].contiguous(),target,beta=.35)
            loss=classification+2.5*location
            optim.zero_grad(set_to_none=True)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(net.parameters(),5.)
            optim.step()
            total+=loss.detach()
        if epoch%4==0:
            average=float(total)/STEPS
            require(math.isfinite(average),'Invalid loss')
            # Hash-named immutable payload, then publish its commit record. A
            # dangling payload can be ignored if the program stops mid-write.
            import io
            payload=io.BytesIO()
            torch.save(dict(recipe=pin,method=method,epoch=epoch,optimizer=optim.state_dict(),
                            state={k:v.cpu() for k,v in net.state_dict().items()}),payload)
            raw=payload.getvalue()
            sha=fingerprint(raw)
            filename=sha+'.pt'
            camera.clips.maps.store(folder/filename,raw)
            record=dict(recipe=pin,method=method,epoch=epoch,loss=average,sha=sha,data=filename)
            camera.clips.maps.seal(folder/(str(epoch)+'.json'),record)
            print(method,epoch,round(average,3),flush=True)
    return record


def run(root):
    torch.set_num_threads(2)
    cv2.setNumThreads(1)
    folder=root/camera.HOME
    pin=camera.clips.maps.seal(folder/'recipe.json',plan(root))
    data=datasets(root)
    groups=pools(data['train'])
    print('samples',list(map(len,groups)),Counter('control' if not t.get('box') else
          'early' if t['t']<=60 else 'late' for t,_,_ in data['calibration']),flush=True)
    require(all(groups),'Insufficient samples')
    weights={k:train(root,k,groups,pin) for k in METHODS}
    return camera.clips.maps.seal(folder/'weights.json',dict(recipe=pin,weights=weights))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('root',type=Path)
    os.umask(0o077)
    print(run(parser.parse_args().root.resolve()))

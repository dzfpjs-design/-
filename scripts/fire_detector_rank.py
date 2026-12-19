"""Learn a smoke centre and size from full, causal detector fields. Offline only."""
import argparse
from io import BytesIO
import json
from pathlib import Path
from time import monotonic

import numpy as np
import torch
from torch import nn
import torch.nn.functional as F

from scripts.fire_codec_train import earliest
from scripts.fire_detector_fields import W,H,WIDTH,checked,checksum,load,require,seal,store
from scripts.fire_ridge_fit import assess
from scripts.fire_ridge_proposals import source,datasets

LOCK = '5619f25c2d624d9d15a7154e83ad59650899d3132cfd325962bfea4730b9d35d'
ARMS = ('current','history')
SEED,ROUNDS,STEPS = 37815,20,40


class CentreNet(nn.Module):
    def __init__(self,arm):
        super().__init__()
        require(arm in ARMS)
        self.history = arm=='history'
        modules = []
        for channels,kernel,dilation in [(6*WIDTH,1,1),(32,3,1),(32,3,2),(32,3,1)]:
            modules.extend([nn.Conv2d(channels,32,kernel,padding=dilation*(kernel//2),
                                      dilation=dilation,bias=False),nn.GroupNorm(4,32),nn.SiLU()])
        self.trunk = nn.Sequential(*modules)
        self.final = nn.Conv2d(32,5,1)
        nn.init.zeros_(self.final.bias)
        with torch.no_grad():
            self.final.bias[0] = -4.

    def forward(self,x):
        if not self.history:
            x = x.reshape(len(x),6,WIDTH,H,W)
            x = torch.cat((x[:,:,:5],torch.zeros_like(x[:,:,5:])),dim=2).reshape(len(x),-1,H,W)
        return self.final(self.trunk(x))


def samples(rows):
    origin = earliest(rows)
    pools = [[],[],[]]
    for i,r in enumerate(rows):
        if r['box'] and r['t']>=0:
            pools[int(r['t']>=60)].append(i)
        elif not r['box'] and r['stamp']<=origin[r['event']]-300:
            pools[2].append(i)
    require(all(pools))
    return pools


def batch(x,rows,pools,rng):
    chosen = np.concatenate([rng.choice(bucket,n) for bucket,n in zip(pools,(4,6,6),strict=True)])
    inputs = x[chosen].astype('float32')
    labels = []
    for i,j in enumerate(chosen):
        box = rows[j]['box']
        if box:
            a,b,c,d = box
            cx,cy = (a+c)*.5,(b+d)*.5
            if rng.random()<.5:
                inputs[i] = inputs[i,:,:,::-1].copy()
                inputs[i,1::WIDTH] *= -1
                cx = 1-cx
            labels.append([cx*W,cy*H,np.log((c-a)*W/5),np.log((d-b)*H/4)])
    require(len(labels)==10)
    return torch.from_numpy(inputs),torch.tensor(labels,dtype=torch.float32)


def loss(y,labels):
    # Sparse positives use a soft exclusion zone, preventing neighbouring
    # cells of the same puff from being fitted as hard background.
    n = len(labels)
    size = len(y)
    rx = torch.arange(W,device=y.device)[None,None,:]+.5-labels[:,0,None,None]
    ry = torch.arange(H,device=y.device)[None,:,None]+.5-labels[:,1,None,None]
    distance = rx**2+ry**2
    centres = (distance<=1.5).float()
    mask = torch.cat(((distance>=9).float(),torch.ones_like(y[n:,0])),dim=0)
    logit = y[:,0]
    prob = logit.sigmoid()
    negative = (F.softplus(logit)*prob.square()*mask).sum()/size
    scale = centres.sum().clamp_min(1)
    positive = (F.softplus(-logit[:n])*(1-prob[:n]).square()*centres).sum()/scale
    targets = torch.stack((-rx.expand(-1,H,-1),-ry.expand(-1,-1,W),
                           labels[:,2,None,None].expand(-1,H,W),labels[:,3,None,None].expand(-1,H,W)),dim=1)
    delta = F.smooth_l1_loss(y[:n,1:],targets,beta=.4,reduction='none')
    return positive+negative+.75*(delta*centres[:,None]).sum()/scale


def decode(output):
    score,x,y,w,h = output
    r,c = np.unravel_index(score.argmax(),score.shape)
    cx,cy = c+.5+np.clip(x[r,c],-2,2),r+.5+np.clip(y[r,c],-2,2)
    width,height = 5*np.exp(np.clip(w[r,c],-2.5,2)),4*np.exp(np.clip(h[r,c],-2.5,2))
    box = np.clip([(cx-width/2)/W,(cy-height/2)/H,(cx+width/2)/W,(cy+height/2)/H],0.,1.)
    return dict(score=float(score[r,c]),box=box.tolist())


@torch.inference_mode()
def predict(model,data,device):
    model.eval()
    result = []
    for start in range(0,len(data),32):
        inputs = torch.from_numpy(data[start:start+32].astype('float32')).to(device)
        output = model(inputs).cpu().numpy()
        require(np.isfinite(output).all())
        result.extend(decode(x) for x in output)
    return result


def open_state(path,pin):
    return torch.load(BytesIO(checked(path,pin)),map_location='cpu',weights_only=True)


def fit(root,encoded,dest,device):
    rows = source(root)
    items = datasets(root,encoded)
    pins = json.loads(checked(dest/'fields/index.json',LOCK))
    train,valid = (load(dest/'fields',k,items[k][1],pins[k]) for k in ('train','valid'))
    pools = samples(rows['train'])
    out = dest/'model'
    recipe = seal(out/'recipe.json',dict(input=LOCK,seed=SEED,epochs=ROUNDS,steps=STEPS,device=device,
                   source=checksum(Path(__file__).read_bytes()),torch=str(torch.__version__)))
    print('samples',list(map(len,pools)),flush=True)
    select = {}
    start = monotonic()
    for arm in ARMS:
        torch.manual_seed(SEED)
        net = CentreNet(arm).to(device)
        optimizer = torch.optim.AdamW(net.parameters(),lr=.001,weight_decay=.01)
        history = []
        folder = out/arm
        for epoch in range(1,ROUNDS+1):
            marker = folder/f'{epoch:02}.json'
            if marker.is_file():
                card = json.loads(marker.read_bytes())
                require(card['recipe']==recipe and card['arm']==arm and card['epoch']==epoch)
                ck = open_state(folder/(card['weights']+'.pt'),card['weights'])
                net.load_state_dict(ck['net'])
                optimizer.load_state_dict(ck['opt'])
            else:
                rng = np.random.default_rng(SEED+epoch)
                net.train()
                optimizer.param_groups[0]['lr'] = .001 if epoch<=12 else .0003
                for _ in range(STEPS):
                    x,y = batch(train,rows['train'],pools,rng)
                    optimizer.zero_grad(set_to_none=True)
                    value = loss(net(x.to(device)),y.to(device))
                    value.backward()
                    torch.nn.utils.clip_grad_norm_(net.parameters(),5.)
                    optimizer.step()
                summary = assess(predict(net,valid,device),rows['valid'])
                blob = BytesIO()
                torch.save(dict(net=net.state_dict(),opt=optimizer.state_dict()),blob)
                data = blob.getvalue()
                key = checksum(data)
                path = folder/(key+'.pt')
                store(path,data)
                open_state(path,key)
                card = dict(recipe=recipe,arm=arm,epoch=epoch,weights=key,**summary)
                seal(marker,card)
            history.append(card)
            print(arm,epoch,card['early'],card['hits'],round(monotonic()-start,1),flush=True)
        select[arm] = max(history,key=lambda v:(v['early'],v['located'],v['hits'],v['quality'],-v['epoch']))
    print('selected',seal(out/'selection.json',select))


if __name__=='__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('root',type=Path)
    p.add_argument('encoded',type=Path)
    p.add_argument('dest',type=Path)
    p.add_argument('--device',required=True,choices=('cpu','mps'))
    args = p.parse_args()
    torch.set_num_threads(4)
    fit(args.root,args.encoded,args.dest,args.device)

"""Learn to rank local changes at detector proposals. No change to alarm scores."""
from pathlib import Path
import argparse
import math

import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

from scripts import fire_lens_features as src
from scripts.fire_onset import read, lock, require, fingerprint, serialize
from scripts.fire_plume_inputs import file_sha

INDEX = dict(dev='c00308d6850063a6fd82847772c22705699ab838e4190d8366e4c4c507ba992a',
             replay='7ea03ed85017789e8c21c0e7804491bd0acd794f615118b3fc2f09ed899030ec')
FOLDS, STEPS, SEED = 5, 420, 42901


def fold(date):
    require(len(date)==8 and date.isdigit(),'Unknown exposure date')
    return int(fingerprint(date.encode())[:12],16)%FOLDS


def normalized(x):
    grey = x[:,:1]/255.
    return torch.cat((grey-.5, (grey-grey.mean((-1,-2),True))*4.,
                      (x[:,1:]-128.)/58.),dim=1).clamp(-3.,3.)


class Verifier(nn.Module):
    def __init__(self):
        super().__init__()
        def stage(i,o):
            return nn.Sequential(nn.Conv2d(i,o,3,padding=1,bias=False),nn.BatchNorm2d(o),
                                  nn.SiLU(),nn.MaxPool2d(2))
        self.vision = nn.Sequential(stage(9,16),stage(16,24),stage(24,32),nn.Flatten())
        self.meta = nn.Sequential(nn.BatchNorm1d(13),nn.Linear(13,16),nn.SiLU())
        self.score = nn.Sequential(nn.Linear(144,48),nn.SiLU(),nn.Dropout(.15),nn.Linear(48,5))

    def forward(self,features,attributes):
        return self.score(torch.cat((self.vision(normalized(features.float())),self.meta(attributes)),dim=1))


def dataset(folder):
    index = read(folder/'crops/index.json',INDEX[folder.name])
    require(index['plan']['code']==file_sha(Path(src.__file__)), 'Feature code changed')
    ids,attrs,boxes,crops = [],[],[],[]
    for record in index['entries']:
        if record['sha'] is None:
            continue
        key = record['key']
        path = folder/'crops'/(key+'.npz')
        require(file_sha(path)==record['sha'],'Changed crop')
        with np.load(path,allow_pickle=False) as f:
            ids.append(key)
            attrs.append(f['attrs'])
            boxes.append(f['boxes'])
            crops.append(f['crops'])
    return ids,np.stack(boxes),np.stack(attrs),np.stack(crops)


def targets(boxes, truth):
    """Measure overlap and regress center offsets and log extents in the proposal frame."""
    n=len(boxes)
    if not truth:
        return np.zeros((n,5),np.float32)
    b=np.asarray(truth,np.float32)
    ov=src.overlap(boxes,b)
    best=b[ov.argmax(1)]
    extent=(boxes[:,2:4]-boxes[:,:2]).clip(1.e-6)
    delta=((best[:,2:4]+best[:,:2])-(boxes[:,2:4]+boxes[:,:2]))*.5/extent
    scale=np.log((best[:,2:4]-best[:,:2]).clip(1.e-6)/extent)
    return np.column_stack([ov.max(1),delta,scale]).astype(np.float32)


def correct(boxes, output):
    require(np.isfinite(output).all(),'Invalid reranking prediction')
    extent=boxes[...,2:4]-boxes[...,:2]
    center=(boxes[...,2:4]+boxes[...,:2])*.5 + output[...,1:3].clip(-.5,.5)*extent
    half=.5*extent*np.exp(output[...,3:5].clip(-.7,.7))
    return np.concatenate([center-half,center+half],-1).clip(0,1)


def objective(prediction, target):
    # Sampled positives come from the first quarter. Other examples are hard negatives.
    quality = ((target[:,0]-.15)/.4).clamp(0.,1.)
    conf = F.binary_cross_entropy_with_logits(prediction[:,0],quality,reduction='none')
    delta = F.smooth_l1_loss(prediction[:,1:],target[:,1:],reduction='none',beta=.12).sum(1)
    return (conf + quality*delta*.8).mean()


def sampling(boxes, target, allowed):
    iou=target[:,:,0]
    pos=np.flatnonzero(((iou>=.28) & allowed[:,None]).any(1))
    negative=np.flatnonzero(allowed)
    require(len(pos) and len(negative),'Insufficient training cases')
    positive={i:np.flatnonzero(iou[i]>=max(.28,iou[i].max()-.28)) for i in pos}
    other={i:np.flatnonzero(iou[i]<.08) for i in negative}
    negative=np.array([i for i in negative if len(other[i])])
    hard={i:other[i][np.argsort(-boxes[i,other[i],4])[:30]] for i in negative}
    def sample(rng):
        frames=np.concatenate((rng.choice(pos,64), rng.choice(negative,192)))
        regions=np.array([v[rng.integers(len(v))] for v in
                         (pool[i] for pool,ids in ((positive,frames[:64]),(hard,frames[64:160]),
                                                   (other,frames[160:])) for i in ids)])
        return frames*boxes.shape[1]+regions
    return sample


def fit(seed,device,allowed,boxes,target,tensors):
    torch.manual_seed(seed)
    rng=np.random.default_rng(seed)
    network=Verifier().to(device)
    optimizer=torch.optim.AdamW(network.parameters(),lr=.0025,weight_decay=.03)
    schedule=torch.optim.lr_scheduler.CosineAnnealingLR(optimizer,STEPS)
    selection=sampling(boxes,target,allowed)
    for i in range(STEPS):
        take=torch.from_numpy(selection(rng)).to(device)
        regions,attr,y=(torch.index_select(x,0,take) for x in tensors)
        if i%2:
            regions=regions.flip(3)
            y[:,1]*=-1
        pred=network(regions,attr)
        loss=objective(pred,y)
        optimizer.zero_grad(set_to_none=True)
        loss.backward()
        optimizer.step()
        schedule.step()
    require(math.isfinite(loss.item()),'Training diverged')
    return network.eval().cpu()


@torch.inference_mode()
def apply(model,regions,attrs):
    out=[]
    for i in range(0,len(regions),1024):
        out.append(model(regions[i:i+1024],attrs[i:i+1024]).cpu().numpy())
    return np.vstack(out)


def stack(data,device):
    return [torch.from_numpy(a.reshape(-1,*a.shape[2:])).to(device) for a in data]


def train(folder,device):
    path=folder/'rank'
    path.mkdir(exist_ok=True,mode=0o700)
    dev=folder/'dev'
    ids,b,a,x=dataset(dev)
    spec=read(dev/'inventory.json',src.SEALED['dev'][0])
    labels={r['key']:r for r in read(dev/'labels.json',spec['files']['labels'])}
    split=np.array([fold(labels[k]['group'][:8]) for k in ids])
    truth=[labels[k]['boxes'] for k in ids]
    y=np.stack([targets(v,t) for v,t in zip(b,truth,strict=True)])
    job=dict(folds=FOLDS,steps=STEPS,seed=SEED,code=file_sha(Path(__file__)),device=device,
             index=INDEX['dev'],torch=str(torch.__version__),groups=np.bincount(split).tolist())
    lock(path/'plan.json',job)
    packed=stack((x,a,y),device)
    result=np.zeros_like(y)
    paths=[]
    for i in range(FOLDS):
        mask=split==i
        require(mask.any(),'Empty held-out fold')
        checkpoint=path/f'fold-{i}.pt'
        receipt=checkpoint.with_suffix('.json')
        if receipt.exists():
            require(read(receipt)['sha']==file_sha(checkpoint),'Fold changed')
            model=restore(checkpoint)
        else:
            model=fit(SEED+i,device,~mask,b,y,packed)
            tmp=checkpoint.with_suffix('.part')
            torch.save(model.state_dict(),tmp)
            tmp.replace(checkpoint)
            lock(receipt,dict(sha=file_sha(checkpoint)))
        paths.append(file_sha(checkpoint))
        result[mask]=apply(model,*stack((x[mask],a[mask]),'cpu')).reshape(mask.sum(),b.shape[1],5)
        print('fold',i,int(mask.sum()),flush=True)
    negative=np.array([not v for v in truth])
    # The maximum held-out control response, never the scores on the reviewed archive.
    cutoff=float(result[negative,:,0].max())+.0001
    report=propose(b,result,ids)
    lock(path/'crossfit.json',report)
    lock(path/'frozen.json',dict(threshold=cutoff,plan=fingerprint(serialize(job)),files=paths,
                                 check=fingerprint(serialize(report))))
    print('cutoff',cutoff,'oof',sum(v['score']>=cutoff for v in report),file_sha(path/'frozen.json'))


def propose(boxes,pred,ids):
    ranked=pred[:,:,0].argmax(axis=1)
    findings=[]
    for i,(key,j) in enumerate(zip(ids,ranked,strict=True)):
        findings.append(dict(key=key,score=float(pred[i,j,0]),before=boxes[i,j,:4].tolist(),
                             after=correct(boxes[i,j],pred[i,j]).tolist(),index=int(j)))
    return findings


def restore(path):
    model=Verifier()
    model.load_state_dict(torch.load(path,weights_only=True,map_location='cpu'))
    return model.eval()


def predict(folder,sha):
    path=folder/'rank'
    frozen=read(path/'frozen.json',sha)
    plan=read(path/'plan.json',frozen['plan'])
    require(plan['code']==file_sha(Path(__file__)) and len(frozen['files'])==FOLDS,'Unrecognized ranker')
    ids,boxes,a,x=dataset(folder/'replay')
    packed=stack((x,a),'cpu')
    parts=[]
    for i,stamp in enumerate(frozen['files']):
        checkpoint=path/f'fold-{i}.pt'
        require(file_sha(checkpoint)==stamp,'Model changed')
        parts.append(apply(restore(checkpoint),*packed))
    out=np.mean(parts,axis=0).reshape(len(ids),boxes.shape[1],5)
    records=propose(boxes,out,ids)
    lock(path/'replay.json',dict(source=INDEX['replay'],frozen=sha,rows=records))
    print(len(records),file_sha(path/'replay.json'))


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('dest',type=Path)
    p.add_argument('--device',default='mps',choices=['cpu','mps'])
    p.add_argument('--predict')
    args=p.parse_args()
    torch.set_num_threads(4)
    if args.predict:
        predict(args.dest,args.predict)
    else:
        train(args.dest,args.device)

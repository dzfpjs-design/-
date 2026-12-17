"""Development-only fit and camera-disjoint calibration for a temporal feature ranker."""
from pathlib import Path
import argparse
import io
import json
import os

import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

from scripts import fire_feature_contrast as pool
from scripts import fire_feature_maps as maps
from scripts.fire_rise_train import eligible

MODES = ('appearance', 'temporal')
SEEDS = (185, 273, 491)
EPOCHS = 16


def boundaries(root):
    """Fail on shared training and replay dates, pixel identity or same-camera observation times."""
    def identities(parts):
        dates, frames, camera, sites = set(), set(), set(), set()
        for part in parts:
            for r in maps.manifest(root,part):
                if part=='valid' and r['site'] not in ('bl','mg'):
                    continue
                dates.add(r['group'][:8])
                frames.add(r['digest'])
                camera.add((r['group'].rsplit('_',1)[-1],r['stamp']))
                sites.add(r['site'])
        return dates,frames,camera,sites
    train = identities(['train'])
    valid = identities(['valid'])
    replay = identities(maps.SOURCES)
    if any(a&b for a,b in zip(train,valid,strict=True)):
        raise ValueError('Unsafe calibration split')
    if any((a|b)&c for a,b,c in zip(train[:3],valid[:3],replay[:3],strict=True)):
        raise ValueError('Overlapping evaluation samples')
    return dict(seen_sites=sorted((train[3]|valid[3])&replay[3]), train_days=len(train[0]),
                calibration_days=len(valid[0]), evaluation_days=len(replay[0]))


def ious(corners, truth):
    width = (torch.minimum(corners[...,2:],truth[...,2:])-torch.maximum(corners[...,:2],truth[...,:2]))
    area = width.clamp_min(0).prod(-1)
    def size(x):
        return (x[...,2:]-x[...,:2]).clamp_min(0).prod(-1)
    return area / (size(corners)+size(truth)-area).clamp_min(1.e-9)


def dataset(root, folder, part):
    if part not in ('train','valid'):
        raise ValueError('Disallowed development data')
    raw=maps.manifest(root,part,labels=True)
    selected=eligible(raw)
    labels={r['digest']:r for r in raw if r['digest'] in selected and
            (part=='train' or r['site'] in ('bl','mg'))}
    features, boxes, truth, times = [],[],[],[]
    for key, values, xy in pool.load(root,folder,part):
        if key not in labels:
            continue
        r=labels[key]
        features.append(values)
        boxes.append(xy)
        truth.append(r['box'] or [0.,0.,0.,0.])
        times.append(r['t'] if r['box'] else -1)
    return (torch.from_numpy(np.stack(features)).float(),torch.from_numpy(np.stack(boxes)),
            torch.tensor(truth,dtype=torch.float32).unsqueeze(1),torch.tensor(times))


def network(dim):
    return nn.Sequential(nn.Linear(dim,64),nn.SiLU(),nn.Linear(64,32),nn.SiLU(),nn.Linear(32,5))


def encode(box,truth):
    wh=(box[...,2:]-box[...,:2]).clamp_min(.0001)
    center=(truth[...,2:]+truth[...,:2]-box[...,2:]-box[...,:2])*.5
    target=(truth[...,2:]-truth[...,:2]).clamp_min(.0001)
    return torch.cat([center/wh,(target/wh).log()],dim=-1).clamp(-1,1)


def decode(box,adjustment):
    wh=box[...,2:]-box[...,:2]
    center=(box[...,2:]+box[...,:2])*.5+adjustment[...,:2].clamp(-.35,.35)*wh
    radius=.5*wh*adjustment[...,2:].clamp(-.7,.7).exp()
    return torch.cat([center-radius,center+radius],dim=-1).clamp(0,1)


def objective(pred,match,shift):
    score=pred[...,0]
    # Normalize positive loss within each image. Large late plumes have many more anchors.
    weight=((match-.16)/.52).clamp(0,1).square()
    weight=weight/weight.sum(-1,keepdim=True).clamp_min(.1)
    reg=F.smooth_l1_loss(pred[...,1:],shift,beta=.15,reduction='none').sum(-1)
    pos=((F.softplus(-score)+1.1*reg)*weight).sum(-1)
    neg=F.softplus(score)*score.sigmoid().square()*(match<.1)
    hard=torch.topk(neg,12,dim=1).values.mean(-1)
    return (pos+3*hard+neg.mean(-1)).mean()


def train_one(x,match,reg,times,seed):
    torch.manual_seed(seed)
    model=network(x.shape[-1])
    optim=torch.optim.AdamW(model.parameters(),lr=.0025,weight_decay=.01)
    scheduler=torch.optim.lr_scheduler.CosineAnnealingLR(optim,T_max=EPOCHS)
    usable=match.amax(1)>.2
    early=torch.where((times>=0)&(times<=60)&usable)[0]
    later=torch.where((times>60)&usable)[0]
    controls=torch.where(times<0)[0]
    if not min(len(early),len(later),len(controls)):
        raise ValueError('Missing development stratum')
    def sample(ids,n):
        return ids[torch.randint(len(ids),(n,))]
    for _ in range(EPOCHS):
        for batch in controls[torch.randperm(len(controls))].split(48):
            indices=torch.cat([batch,sample(early,12),sample(later,12)])
            optim.zero_grad(set_to_none=True)
            loss=objective(model(x[indices]),match[indices],reg[indices])
            loss.backward()
            nn.utils.clip_grad_norm_(model.parameters(),max_norm=3.,error_if_nonfinite=True)
            optim.step()
        scheduler.step()
    return model.eval()


@torch.no_grad()
def score(models,normalized,boxes):
    pred=torch.stack([net(normalized) for net in models]).mean(dim=0)
    ids=pred[...,0].argmax(dim=1)
    which=torch.arange(len(ids))
    first=pred[which,ids]
    return first[:,0],decode(boxes[which,ids],first[:,1:])


def normalize(x,mean,scale):
    return ((x[...,:len(mean)]-mean)/scale).clamp(-7,7)


def estimate(model, valid):
    net,mean,scale=model
    scores,coords=score(net,normalize(valid[0],mean,scale),valid[1])
    positive=valid[3]>=0
    if not positive.any() or positive.all() or not torch.isfinite(scores).all():
        raise ValueError('No calibration controls')
    limit=float(scores[~positive].max())+.0001
    matches=ious(coords,valid[2][:,0])>=.5
    return dict(threshold=limit,controls=int((~positive).sum()),positive=int(positive.sum()),
                located=int((matches & (scores>=limit)).sum()),top1=int(matches.sum()))


def reload_model(file,sha):
    raw=maps.checked(file,sha)
    target=torch.load(io.BytesIO(raw),map_location='cpu',weights_only=True)
    nets=[]
    for params in target['members']:
        net=network(len(target['mean']))
        net.load_state_dict(params)
        nets.append(net.eval())
    if len(nets)!=len(SEEDS):
        raise ValueError('Incomplete ensemble')
    return nets,target['mean'],target['scale']


def build(root,folder):
    torch.set_num_threads(4)
    torch.use_deterministic_algorithms(True)
    dest=folder/'rank'
    sources=[maps.digest(Path(x).read_bytes()) for x in (__file__,maps.__file__,pool.__file__)]
    subsets={part:maps.digest((folder/'contrast'/part/'index.json').read_bytes()) for part in ('train','valid')}
    recipe=maps.seal(dest/'recipe.json',dict(source=sources,subsets=subsets,limits=boundaries(root),
        policy='max-negative+0.0001',epochs=EPOCHS,seeds=SEEDS,torch=str(torch.__version__)))
    train=dataset(root,folder,'train')
    valid=dataset(root,folder,'valid')
    x,boxes,truth,times=train
    match=ious(boxes,truth)
    reg=encode(boxes,truth)
    report={}
    print(recipe,len(x),len(valid[0]),flush=True)
    for mode in MODES:
        file=dest/(mode+'.pt')
        marker=file.with_suffix('.json')
        if marker.exists():
            item=json.loads(marker.read_bytes())
            if item['recipe']!=recipe:
                raise ValueError('Changed development plan')
            model=reload_model(file,item['sha'])
            if estimate(model,valid)!=item['calibration']:
                raise ValueError('Cannot reproduce calibration')
        else:
            dim=pool.CURRENT if mode=='appearance' else x.shape[-1]
            scale,mean=torch.std_mean(x[...,:dim],dim=(0,1))
            scale=scale.clamp_min(.01)
            norm=normalize(x,mean,scale)
            nets=[]
            for seed in SEEDS:
                nets.append(train_one(norm,match,reg,times,seed))
                print(mode,seed,flush=True)
            stream=io.BytesIO()
            torch.save(dict(mean=mean,scale=scale,members=[net.state_dict() for net in nets]),stream)
            sha=maps.store(file,stream.getvalue())
            calibration=estimate(reload_model(file,sha),valid)
            item=dict(recipe=recipe,sha=sha,calibration=calibration)
            maps.seal(marker,item)
        report[mode]=item
        print(mode,item['calibration'],flush=True)
    print('model',maps.seal(dest/'frozen.json',report),flush=True)


if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('folder',type=Path)
    args=parser.parse_args()
    build(args.root,args.folder)

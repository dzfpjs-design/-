"""Recheck isolated motion candidates against hard foreground lookalikes in early camera history."""
import argparse
import math
import os
from pathlib import Path

import cv2
import numpy as np
import torch
from torch import nn

from scripts import fire_peak_inputs as peaks
from scripts.fire_onset import read, require, fingerprint, serialize
from scripts.fire_onset_rank import iou

SEED = 18831
ROUNDS = 20
STEPS = 36
CHECKS = (4,8,12,16,20)
SCORING = ('motion','isolation','patch','joint')
FOLDER = 'ranker'


def inside(raw,truth):
    a,b,c,d = raw
    return truth[0] <= (a+c)/2 <= truth[2] and truth[1] <= (b+d)/2 <= truth[3]


def adjust(box,scale):
    a,b,c,d = box
    u,v = (c-a)*(scale-1)*.5,(d-b)*(scale-1)*.5
    return [max(0.,a-u),max(0.,b-v),min(1.,c+u),min(1.,d+v)]


def calibration_scale(items):
    # Estimate the systematic size offset on development annotations only.
    widths = []
    for row,entry,_ in items:
        if not (mark:=row.get('box')):
            continue
        top = entry['peaks'][0]['box']
        if inside(top,mark):
            area = lambda b:(b[2]-b[0])*(b[3]-b[1])
            widths.append(math.sqrt(area(mark)/area(top)))
    require(len(widths)>=4,'Not enough calibration examples')
    return round(float(np.clip(np.median(widths),.8,1.6)),4)


def dataset(root,part):
    require(part in peaks.DEV,'Development partitions only')
    _,cache = peaks.cached(root,part)
    labels = {}
    if part!='ridge':
        tags = peaks.clips.maps.manifest(root,part,True)
        labels = {r['digest']:r for r in tags}
        allowed = peaks.fit.prior.eligible(tags)
    rows = []
    for entry in cache:
        if not entry['peaks'] or (labels and entry['key'] not in allowed):
            continue
        label = labels.get(entry['key'],{})
        require(label.get('box') or not label or label['t']<0,'Unlabelled frame after ignition')
        rows.append((label,entry,peaks.decode(root/peaks.HOME/part,entry)))
    return rows


def sets(items):
    first,developed,hard,other = [],[],[],[]
    for label,entry,patches in items:
        if label.get('box'):
            for i,peak in enumerate(entry['peaks']):
                if inside(peak['box'],label['box']):
                    (first if label['t']<=60 else developed).append(patches[i])
        else:
            require(label['t']<=-300,'A negative must precede the archive onset')
            hard.append((entry['peaks'][0]['score'],patches[0]))
            other.extend(patches[1:])
    negatives = [p for _,p in sorted(hard,key=lambda z:-z[0])]
    return [first,developed,negatives[:len(negatives)//5],negatives,other]


def augment(x,rng):
    side = int(rng.integers(78,113))
    i,j = rng.integers(0,peaks.EDGE-side+1,size=2)
    out = cv2.resize(x[i:i+side,j:j+side], (96,96), interpolation=cv2.INTER_LINEAR)
    if rng.random()>.5:
        out = out[:,::-1]
    out = out.astype('f')-128.
    out[:,:,:10] *= float(rng.uniform(.6,1.35))
    out[:,:,10:] += rng.normal(0,10,size=2).astype('f')
    return out.clip(-128.,127.)


class Review(nn.Module):
    """Measure changes against this particular patch's earlier activity."""
    def __init__(self):
        super().__init__()
        def block(a,b):
            return nn.Sequential(nn.Conv2d(a,b,3,2,1,bias=False),nn.BatchNorm2d(b),nn.SiLU(),
                nn.Conv2d(b,b,3,1,1,bias=False),nn.BatchNorm2d(b),nn.SiLU())
        self.stem = nn.Sequential(block(14,16),block(16,24),block(24,32),block(32,48))
        self.out = nn.Linear(96,1)

    def forward(self,x):
        changes = x[:,:10].reshape(len(x),5,2,*x.shape[2:])
        history = changes[:,:3]
        latest = changes[:,3:]
        amp = history.abs().mean(1)
        combined = torch.cat([x[:,10:12],latest.flatten(1,2),amp,history.mean(1),
                              latest.abs().amax(1)-amp,latest.mean(1)-history.mean(1)],dim=1)
        z = self.stem(combined)
        return self.out(torch.cat([z.mean((2,3)),z.amax((2,3))],1)).flatten()


def tensor(batch,device):
    return torch.from_numpy(batch).to(device=device,dtype=torch.float32).permute(0,3,1,2)/28.


@torch.inference_mode()
def predict(model,inputs,device):
    model.eval()
    flat = inputs.reshape(-1,peaks.EDGE,peaks.EDGE,peaks.clips.C)
    logits = []
    for i in range(0,len(flat),96):
        x = flat[i:i+96].astype('f')-128.
        logits.extend(model(tensor(x,device)).cpu().tolist())
    values = np.array(logits).reshape(len(inputs),peaks.COUNT)
    require(np.isfinite(values).all(),'Invalid review score')
    return values


def choose(entry,logits,method):
    # No site, time, relative position or annotation is provided to the classifier.
    def key(i):
        p = entry['peaks'][i]
        iso = min(4.,p['contrast']) + .45*p['margin'] - .45*math.log1p(p['crowd'])
        local = min(6.,max(-6.,float(logits[i])))
        return dict(motion=p['score'],isolation=iso,patch=local,
                    joint=p['score']*.5 + local*.42 + iso*.48)[method]
    pos = max(range(peaks.COUNT),key=key)
    return dict(score=key(pos),box=entry['peaks'][pos]['box'],rank=pos+1)


def assess(rows,values,method,scale):
    accounts = [[],[]]
    truth = []
    for (label,entry,_),scores in zip(rows,values,strict=True):
        pick = choose(entry,scores,method)
        if label.get('box'):
            box = adjust(pick['box'],scale)
            truth.append((label['t'],pick['score'],inside(pick['box'],label['box']),iou(box,label['box'])))
        else:
            accounts[int(not label)].append(pick['score'])
    require(all(len(group)>=2 for group in accounts) and truth,'Incomplete calibration')
    threshold = max(sorted(group)[-2] for group in accounts)
    counts = [sum(x>threshold for x in group) for group in accounts]
    eligible = [(t,good,overlap) for t,s,good,overlap in truth if s>threshold]
    rank = [sum(t<=60 and good for t,good,_ in eligible),
            sum(good for _,good,_ in eligible),sum(v>=.5 for _,_,v in eligible),
            -sum(counts),-sum(not good for _,good,_ in eligible)]
    return dict(method=method,cutoff=threshold,scale=scale,rank=rank,pre=counts[0],day=counts[1],
                early=sum(t<=60 for t,*_ in truth),total=len(truth))


def plan(root,device):
    base = root/peaks.HOME
    populations = [peaks.fit.identities(peaks.clips.read(root,p)[0]) for p in peaks.DEV]
    for i,part in enumerate(populations):
        for other in populations[:i]:
            peaks.replay.disjoint(part,other)
    return dict(seed=SEED,rounds=ROUNDS,steps=STEPS,device=device,torch=str(torch.__version__),
                code=[peaks.clips.source.file_sha(Path(s)) for s in (__file__,peaks.__file__)],
                inputs={p:peaks.clips.source.file_sha(base/p/'index.json') for p in peaks.DEV})


def train(root,device):
    peaks.clips.init()
    torch.set_num_threads(2)
    folder = root/peaks.HOME/FOLDER
    pin = peaks.clips.maps.seal(folder/'recipe.json',plan(root,device))
    pool = sets(dataset(root,'train'))
    print('samples',list(map(len,pool)),flush=True)
    valid = dataset(root,'valid')+dataset(root,'ridge')
    scale = calibration_scale(valid)
    batch = np.stack([i[-1] for i in valid])
    torch.manual_seed(SEED)
    model = Review().to(device)
    opt = torch.optim.AdamW(model.parameters(),lr=.001,weight_decay=.01)
    truth = torch.tensor([1.]*18+[0.]*18,device=device)
    results = []
    for n in range(1,ROUNDS+1):
        rng = np.random.default_rng(SEED+n)
        path = folder/f'{n}.pt'
        tag = folder/f'{n}.json'
        if tag.exists():
            record = read(tag)
            require(record['plan']==pin and record['epoch']==n,'Wrong recovery point')
            checkpoint = peaks.fit.restore(path,record['weights'])
            require(checkpoint['epoch']==n and checkpoint['plan']==pin,'Checkpoint mismatch')
            opt.load_state_dict(checkpoint['optimizer'])
            model.load_state_dict(checkpoint['weights'])
        else:
            model.train()
            for group in opt.param_groups:
                group['lr'] = .00008+.00092*(1+math.cos(math.pi*(n-1)/ROUNDS))/2
            for _ in range(STEPS):
                items = [augment(group[i],rng) for group,count in zip(pool,(12,6,8,6,4),strict=True)
                         for i in rng.integers(len(group),size=count)]
                loss = nn.functional.binary_cross_entropy_with_logits(model(tensor(np.stack(items),device)),truth)
                require(math.isfinite(loss.item()),'Diverged')
                opt.zero_grad(set_to_none=True)
                loss.backward()
                nn.utils.clip_grad_norm_(model.parameters(),5.)
                opt.step()
            checkpoint = dict(weights={k:v.cpu() for k,v in model.state_dict().items()},
                              optimizer=opt.state_dict(),epoch=n,plan=pin)
            if path.exists():
                require(not path.is_symlink(),'Unexpected checkpoint path')
                path.unlink()  # Interrupted write without a matching completion marker.
            sha = peaks.fit.store(path,checkpoint)
            record = dict(plan=pin,weights=sha,epoch=n)
            if n in CHECKS:
                values = predict(model,batch,device)
                record['choices'] = [assess(valid,values,method,scale) for method in SCORING]
            peaks.clips.maps.seal(tag,record)
        for choice in record.get('choices',[]):
            results.append(dict(epoch=n,weights=record['weights'],**choice))
        print('epoch',n,[(r['method'],r['rank']) for r in record.get('choices',[])],flush=True)
    selection = dict(plan=pin,models={k:max([r for r in results if r['method']==k],
                         key=lambda r:r['rank']) for k in SCORING})
    print('frozen',peaks.clips.maps.seal(folder/'selected.json',selection),flush=True)


if __name__=='__main__':
    os.umask(0o077)
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('root',type=Path)
    cli.add_argument('--device',choices=('mps','cpu'),default='mps')
    args=cli.parse_args()
    train(args.root.resolve(),args.device)

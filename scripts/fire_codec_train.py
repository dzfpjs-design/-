"""Controlled smoke localization experiment. No deployment or live camera access."""
from collections import Counter
import argparse
import math
import os
from pathlib import Path
from time import monotonic

import cv2
import numpy as np
import torch
import torch.nn.functional as F

from scripts.fire_bench import checksum, save
from scripts.fire_codec_views import samples
from scripts.fire_feature_maps import seal
from scripts.fire_fine_data import manifest
from scripts.fire_pair_model import PlumeNet, conv, best, loss
from scripts.fire_pair_train import iou
from scripts.fire_prior_cues import require

SEED, EPOCHS, STEPS = 732051, 24, 32
ARMS = ('plain','mixed','paired')


def init(device):
    torch.manual_seed(SEED)
    net = PlumeNet()
    net.stem[0] = conv(12,24,2,5)
    return net.to(device)


def normalize(x):
    image = x.float().permute(0,3,1,2)
    return torch.cat([(image[:,:3]-125)/64., (image[:,3:9]-128)/32.,
                      (image[:,9:]-6)/10.],dim=1).clamp(-5,5).contiguous()


def earliest(entries):
    zero = {}
    for r in entries:
        time = r['stamp']-r['t']
        zero[r['event']] = min(zero.get(r['event'],time),time)
    return zero


def choose_targets(entries, data):
    # Use all annotated plumes, including detector misses. Background samples precede
    # the earliest archive zero across viewpoints of that event by at least five minutes.
    zero = earliest(entries)
    pools = [[],[],[]]
    for i,(r,(state,_)) in enumerate(zip(entries,data,strict=True)):
        if not r['target'] or state != 'ok':
            continue
        if r['box']:
            require(r['t']>=0)
            pools[int(r['t']>=60)].append(i)
        elif r['t']<0 and r['stamp'] <= zero[r['event']]-300:
            pools[2].append(i)
    return pools


def batch(entries,data,pools,rng,arm):
    ids = np.concatenate([rng.choice(indices,count,replace=False)
                          for indices,count in zip(pools,(4,7,7),strict=True)])
    images,targets = [],[]
    flip = rng.random()<.5
    for i in ids:
        frames = data[i][1]
        images.append(frames[1:] if arm=='plain' else frames)
        box = entries[i]['box']
        if box:
            l,t,r,b = box
            x = (l+r)*.5
            targets.append([1,1-x if flip else x,(t+b)*.5,r-l,b-t])
        else:
            targets.append([0.]*5)
    # The same scene, geometry and label are used for both members of each pair.
    image = torch.from_numpy(np.concatenate(images,axis=0))
    if flip:
        image = image.flip(2)
    y = torch.tensor(targets,dtype=torch.float32)
    return image,y if arm=='plain' else y.repeat_interleave(2,dim=0)


def objective(pred,y,arm):
    core = loss(pred,y)
    if arm != 'paired':
        return core
    # Only couple the two renditions of the same picture. No future image or
    # third-party teacher is used. Emphasize inconsistent peaks over easy sky.
    left,right = pred[::2,0].sigmoid(),pred[1::2,0].sigmoid()
    diff = (left-right).square().flatten(1)
    return core+2.*diff.topk(8,dim=1).values.mean()


@torch.inference_mode()
def forecast(net, data, device):
    net.eval()
    out = [dict(state=state) for state,_ in data]
    ids = [i for i,(state,_) in enumerate(data) if state=='ok']
    for offset in range(0,len(ids),12):
        selected = ids[offset:offset+12]
        x = torch.from_numpy(np.stack([data[i][1][0] for i in selected])).to(device)
        results = best(net(normalize(x)))
        for i,p in zip(selected,results,strict=True):
            out[i].update(p)
    return out


def calibrate(rows, guesses):
    zero = earliest(rows)
    negative = [p['score'] for r,p in zip(rows,guesses,strict=True)
                if r['stamp']<=zero[r['event']]-300 and p['state']=='ok']
    require(len(negative)>=50)
    limit = max(negative)
    good = early = 0
    utility = 0.
    for row,guess in zip(rows,guesses,strict=True):
        if row['box'] and guess.get('score',0.)>limit:
            match = iou((row['box'],guess['box']))
            good += int(match>=.5)
            early += int(match>=.5 and 0<=row['stamp']-zero[row['event']]<60)
            utility += match
    return dict(limit=limit,negative=len(negative),hits=good,early=early,overlap=utility)


def decision(log):
    ranked = [r for r in log if 'limit' in r]
    # Selection is confined to the validation cameras and fixed before the test replay.
    return max(ranked,key=lambda r:(r['early'],r['hits'],r['overlap'],-r['epoch']))


def protocol(pin, device):
    modules = ('fire_codec_train','fire_codec_views','fire_codec_pairs','fire_fine_data',
               'fire_pair_model','fire_pair_train')
    return dict(index=pin, device=device, torch=str(torch.__version__), cv=cv2.__version__,
                np=np.__version__, epochs=EPOCHS, steps=STEPS, seed=SEED,
                sources={k:checksum(Path(__file__).with_name(k+'.py').read_bytes()) for k in modules})


def save_state(file, value):
    temp = file.with_suffix('.writing')
    with temp.open('wb') as stream:
        torch.save(value,stream)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temp,file)


def fit(folder, device, method, arm, train, views, valid, validation, pools):
    folder.mkdir(parents=True,exist_ok=True)
    path = folder/'resume.pt'
    model = init(device)
    optimizer = torch.optim.AdamW(model.parameters(),lr=.001,weight_decay=.005)
    log = []
    if path.exists():
        state = torch.load(path,map_location='cpu',weights_only=True)
        require(state['method']==method and state['arm']==arm)
        model.load_state_dict(state['net'])
        optimizer.load_state_dict(state['opt'])
        log = state['log']
        require([r['epoch'] for r in log]==list(range(1,len(log)+1)) and len(log)<=EPOCHS)
    for epoch in range(len(log)+1,EPOCHS+1):
        model.train()
        start = monotonic()
        rng = np.random.default_rng(SEED+epoch)
        lr = .0012*(.06+.94*math.cos(math.pi*(epoch-1)/(2*EPOCHS))**2)
        optimizer.param_groups[0]['lr'] = lr
        losses = []
        for _ in range(STEPS):
            x,y = batch(train,views,pools,rng,arm)
            optimizer.zero_grad(set_to_none=True)
            value = objective(model(normalize(x.to(device))),y.to(device),arm)
            value.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(),8.)
            optimizer.step()
            losses.append(value.detach())
        mean = float(torch.stack(losses).mean().cpu())
        require(math.isfinite(mean))
        entry = dict(epoch=epoch,loss=mean,seconds=round(monotonic()-start,3))
        if epoch%4==0:
            entry.update(calibrate(valid,forecast(model,validation,device)))
            weights = folder/f'model-{epoch:02}.pt'
            save_state(weights,model.state_dict())
            entry['weights'] = checksum(weights.read_bytes())
        log.append(entry)
        save_state(path,dict(method=method,arm=arm,log=log,net=model.state_dict(),opt=optimizer.state_dict()))
        save(folder/'progress.json',log)
        print(arm,epoch,round(mean,4),entry['seconds'],entry.get('hits','-'),flush=True)
    best_entry = decision(log)
    require(checksum((folder/f"model-{best_entry['epoch']:02}.pt").read_bytes())==best_entry['weights'])
    return dict(epoch=best_entry['epoch'], limit=best_entry['limit'], weights=best_entry['weights'])


def train(root, output, pin, device):
    torch.set_num_threads(4)
    cv2.setNumThreads(1)
    directory = output/'fit'
    method = seal(directory/'method.json',protocol(pin,device))
    sets = []
    stats = {}
    for name in ('train','valid'):
        rows = manifest(root/'烟羽专用训练/history',name)
        views = samples(output/'data',pin,name,rows,paired=name=='train')
        stats[name] = dict(Counter(s for s,_ in views))
        print(name,stats[name],flush=True)
        sets.extend([rows,views])
    pools = choose_targets(*sets[:2])
    stats['samples'] = list(map(len,pools))
    print('samples',stats['samples'],flush=True)
    seal(directory/'summary.json',stats)
    result = {arm:fit(directory/arm,device,method,arm,*sets,pools) for arm in ARMS}
    print(seal(directory/'selection.json',dict(method=method,models=result)),flush=True)


if __name__=='__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('root',type=Path)
    ap.add_argument('output',type=Path)
    ap.add_argument('--pin',required=True)
    ap.add_argument('--device',choices=('cpu','mps'),required=True)
    train(**vars(ap.parse_args()))

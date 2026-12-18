"""Train a patch localizer on original imagery; hold out whole dates of calibration cameras."""
import argparse
from collections import Counter
import io
import math
import os
from pathlib import Path
import time

import numpy as np
import torch

from scripts import fire_sprout_frames as data, fire_sprout_net as model
from scripts.fire_onset import read, require, fingerprint

PLAN = '3941b3a3e63f3f9f0a3100c4953ea5786c07e2b8f7f521a10deb931d78d268a6'
PINS = {
    'train':'f11a9a4933dd5202848f4456685b8e46c2b4953c6b71eb66dd62515c301b1984',
    'valid':'9c10ae4d4ae1b9af128b9fc5c24579c0334b89f16267f34b7359950d9999793c',
    'ridge':'551b9eeaff308e0d5e03ffffa3ed06c334286979e73c8b27741c749be79f7540',
}
SEED = 284019
STEPS = 40
CHECKS = (6,12,18,24,30,36)


def metadata(root):
    plan = read(root/data.HOME/'crops.json',PLAN)
    require(plan==data.recipe(root),'Camera source, program or crop changed')
    return plan


def protocol():
    return dict(plan=PLAN,splits=PINS,seed=SEED,steps=STEPS,checks=list(CHECKS),torch=str(torch.__version__),
                code=[fingerprint(Path(p).read_bytes()) for p in (__file__,model.__file__)],
                device='mps')


def samples(root,plan,part):
    require(part in PINS,'Replay excluded from training and calibration')
    tags = data.clips.maps.manifest(root,part,True) if part!='ridge' else []
    lookup = {r['digest']:r for r in tags}
    zones = data.native.holdout(tags) if part=='train' else {}
    allowed = data.native.fitting.prior.eligible(tags)
    for batch,tiles in data.read_batches(root,part,plan,PLAN,PINS[part]):
        offset = 0
        for row in batch:
            k = row['key']
            zone = zones.get(k,'calibration')
            subset = tiles[offset:offset+len(row['regions'])]
            offset += len(subset)
            if zone=='exclude' or (tags and k not in allowed):
                continue
            if zone!='train':
                require(not any(p['kind']=='label' for p in row['regions']),'Label inside calibration')
            yield zone,lookup.get(k,{}),row,subset


def target(box,rect):
    x,y,w,h = rect
    l,t,r,b = box
    cx,cy = ((l+r)/2-x)/w,((b+t)/2-y)/h
    a,c = (r-l)/w,(b-t)/h
    if not (.12<cx<.88 and .12<cy<.88 and max(a,c)<=.96):
        return None
    return (cx,cy,a,c)


def training(root,plan):
    groups = {k:[] for k in ('early','later','matched','negative')}
    audit = Counter()
    for zone,tag,row,pixels in samples(root,plan,'train'):
        if zone!='train':
            continue
        box = tag.get('box')
        early = box and tag['t']<=60
        guided = 0
        for region,img in zip(row['regions'],pixels,strict=True):
            if not box:
                require(region['kind']!='label' and tag['t']<=-300,'Invalid negative')
                groups['negative'].append((img,(0.,0.,0.,0.)))
                continue
            label = target(box,region['rect'])
            if label is None:
                continue
            if region['kind']=='label':
                guided += 1
                groups['early' if early else 'later'].append((img,label))
            else:
                groups['matched'].append((img,label))
        if guided:
            audit['early_images' if early else 'later_images'] += 1
            w,h = tag['size']
            l,t,r,b = box
            if early and max(w*(r-l),h*(b-t))<=48:
                audit['small_early_images'] += 1
    require(all(groups.values()),'No fitting examples in one of the strata')
    return groups,dict(**audit,**{k:len(v) for k,v in groups.items()})


def batch(groups,rng):
    pixels,targets = [],[]
    for key,n in (('early',9),('later',5),('matched',6),('negative',20)):
        group = groups[key]
        for i in rng.integers(0,len(group),size=n):
            image,(x,y,w,h) = group[i]
            if rng.random()<.5:
                image = image[:,:,::-1]
                x = 1.-x if w else 0.
            pixels.append(image)
            targets.append((x,y,w,h))
    return np.stack(pixels),np.array(targets,np.float32)


def restore(folder,epoch,pin,digest):
    record = read(folder/f'round-{epoch}.json',digest)
    require(record['protocol']==pin and record['epoch']==epoch,'Wrong training checkpoint')
    values = data.native.fitting.restore(folder/(record['sha']+'.pt'),record['sha'])
    require(values['protocol']==pin and values['epoch']==epoch,'Changed model content')
    return values


def train(root):
    data.clips.init()
    torch.set_num_threads(2)
    torch.manual_seed(SEED)
    folder = root/data.HOME/'fit'
    spec = metadata(root)
    groups,stats = training(root,spec)
    pin = data.seal(folder/'config.json',dict(**protocol(),counts=stats))
    print(pin,stats,flush=True)
    device = 'mps'
    network = model.Finder().to(device)
    optimizer = torch.optim.AdamW(network.parameters(),lr=.002,weight_decay=.005)
    records = {}
    start = 0
    for epoch in CHECKS:
        path = folder/f'round-{epoch}.json'
        if not path.exists():
            break
        sha = fingerprint(path.read_bytes())
        state = restore(folder,epoch,pin,sha)
        network.load_state_dict(state['weights'])
        optimizer.load_state_dict(state['optimizer'])
        records[str(epoch)] = sha
        start = epoch
    for epoch in range(start+1,CHECKS[-1]+1):
        begin = time.monotonic()
        rng = np.random.default_rng(SEED+epoch)
        optimizer.param_groups[0]['lr'] = .00012+.0017*(1+math.cos(math.pi*(epoch-1)/CHECKS[-1]))/2
        network.train()
        total = 0
        for _ in range(STEPS):
            x,y = batch(groups,rng)
            out = network(torch.from_numpy(x).to(device))
            loss = model.objective(out,torch.from_numpy(y).to(device))
            optimizer.zero_grad(set_to_none=True)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(network.parameters(),4.)
            optimizer.step()
            total += loss.detach()
        avg = float(total)/STEPS
        require(math.isfinite(avg),'Diverged loss')
        print(epoch,round(avg,5),round(time.monotonic()-begin,2),flush=True)
        if epoch in CHECKS:
            buffer = io.BytesIO()
            torch.save(dict(weights=network.state_dict(),optimizer=optimizer.state_dict(),
                            epoch=epoch,protocol=pin),buffer)
            raw = buffer.getvalue()
            sha = fingerprint(raw)
            data.clips.maps.store(folder/(sha+'.pt'),raw)
            records[str(epoch)] = data.seal(folder/f'round-{epoch}.json',
                                            dict(protocol=pin,epoch=epoch,sha=sha,loss=avg))
    print(data.seal(folder/'trained.json',dict(protocol=pin,rounds=records)))


if __name__=='__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    train(parser.parse_args().root.resolve())

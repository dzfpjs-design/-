"""Train two isolated development candidates and freeze selection before evaluation."""
import argparse
from io import BytesIO
import json
from pathlib import Path
from time import monotonic

import numpy as np
import torch
from torch.nn import functional as F

from scripts.fire_bench import checksum
from scripts.fire_codec_train import earliest
from scripts.fire_feature_maps import checked,seal,store
from scripts.fire_fine_data import manifest
from scripts.fire_prior_cues import require
from scripts.fire_ridge_model import PatchNet,load_views,matched,predict,targets
from scripts.fire_ridge_views import TRAIN_AUG,intersection

SEED = 369008
ROUNDS = 18
STEPS = 56
ARMS = ('single','temporal')


def pools(rows,views):
    """Matched examples for the two ablation arms. Unknown or missing boxes are not negatives."""
    origin = earliest(rows)
    data = [[],[],[],[]]
    for i,(r,(geom,_,stable)) in enumerate(zip(rows,views,strict=True)):
        if not stable or not len(geom):
            continue
        if r['box']:
            gt = np.array(r['box'])
            iou = intersection(geom,gt[None,:])[:,0]
            positive = np.flatnonzero(iou>=.32)
            if len(positive):
                labels = targets(geom[positive],gt)
                data[int(r['t']>=60)].append((i,positive,labels))
            # Do not train on near misses at the plume or use augmented negatives.
            margin = (gt[2:]-gt[:2])*.6
            large = gt+np.r_[-margin,margin]
            far = np.flatnonzero(intersection(geom[:-TRAIN_AUG],large[None,:])[:,0]==0)
            if len(far):
                data[2].append((i,far,None))
        elif r['stamp'] <= origin[r['event']]-300:
            # Proxy for background workload only, never accepted as no-fire truth.
            data[3].append((i,np.arange(len(geom)),None))
    require(all(data))
    return data


def draw(views,parts,rng):
    samples,ys = [],[]
    for k,(pool,n) in enumerate(zip(parts,(16,48,48,80),strict=True)):
        for j in rng.integers(len(pool),size=n):
            index,choices,labels = pool[j]
            images = views[index][1]
            if k < 2:
                detected = np.flatnonzero(choices<len(images)-TRAIN_AUG)
                q = rng.choice(detected) if len(detected) and rng.random()<.65 else rng.integers(len(choices))
                truth = np.r_[1.,labels[q]]
            else:
                confidence = views[index][0][choices,4:6].max(axis=1)
                q = rng.choice(np.argsort(-confidence)[:6]) if rng.random()<.68 else rng.integers(len(choices))
                truth = np.zeros(5)
            image = images[choices[q]]
            if rng.random()<.5:
                image = image[:,::-1]
                truth[1] *= -1
            samples.append(image)
            ys.append(truth)
    return np.stack(samples),np.asarray(ys,np.float32)


def assess(pred,rows):
    origin = earliest(rows)
    background = [p['score'] for p,r in zip(pred,rows,strict=True)
                  if p and r['stamp']<=origin[r['event']]-300 and not r['box']]
    require(len(background)>50)
    limit = max(background)
    by_group, total, early, quality = set(),0,set(),0.
    for p,r in zip(pred,rows,strict=True):
        if not p or p['score']<=limit or not r['box']:
            continue
        iou = matched(p['box'],r['box'])
        quality += iou
        if iou>=.50:
            total += 1
            by_group.add(r['group'])
            if 0<=r['t']<60:
                early.add(r['group'])
    return dict(threshold=limit,background=len(background),early=len(early),
                located=len(by_group),hits=total,quality=round(quality,6))


def configure(folder,indices,device):
    return seal(folder/'recipe.json',dict(train=indices['train'],valid=indices['valid'],device=device,
                seed=SEED,rounds=ROUNDS,steps=STEPS,arms=ARMS,version=str(torch.__version__),
                scripts={file.name:checksum(file.read_bytes()) for file in
                         (Path(__file__),Path(__file__).with_name('fire_ridge_model.py'))}))


def fit(root,dest,pins,device):
    torch.set_num_threads(4)
    recipe = configure(dest/'fit',pins,device)
    rows = {s:manifest(root/'烟羽专用训练/history',s) for s in ('train','valid')}
    sets = {s:load_views(dest,s,pins[s],len(records)) for s,records in rows.items()}
    parts = pools(rows['train'],sets['train'])
    print('training pools',list(map(len,parts)),flush=True)
    selected = {}
    for name in ARMS:
        temporal = name=='temporal'
        torch.manual_seed(SEED)
        model = PatchNet(temporal).to(device)
        optimizer = torch.optim.AdamW(model.parameters(),lr=.0018,weight_decay=.002)
        folder = dest/'fit'/name
        history = []
        started = monotonic()
        for epoch in range(1,ROUNDS+1):
            marker = folder/f'{epoch:02}.json'
            if marker.is_file():
                entry = json.loads(marker.read_bytes())
                require(entry['epoch']==epoch and entry['recipe']==recipe and entry['name']==name)
                data = torch.load(BytesIO(checked(folder/(entry['sha']+'.pt'),entry['sha'])),map_location='cpu',weights_only=True)
                model.load_state_dict(data['net'])
                optimizer.load_state_dict(data['optimizer'])
            else:
                rng = np.random.default_rng(SEED+epoch)
                torch.manual_seed(SEED+epoch)
                model.train()
                for group in optimizer.param_groups:
                    group['lr']=float(.0018*(.12+.88*(1+np.cos(np.pi*(epoch-1)/ROUNDS))/2))
                for step in range(STEPS):
                    crops,labels = draw(sets['train'],parts,rng)
                    im,y = torch.from_numpy(crops).to(device),torch.from_numpy(labels).to(device)
                    optimizer.zero_grad(set_to_none=True)
                    out = model(im)
                    cls = F.binary_cross_entropy_with_logits(out[:,0].contiguous(),y[:,0].contiguous(),reduction='none')
                    loc = F.smooth_l1_loss(out[:64,1:].contiguous(),y[:64,1:].contiguous(),beta=.12)
                    objective = (cls*(1-torch.exp(-cls))).mean()+.75*loc
                    objective.backward()
                    optimizer.step()
                scores = assess(predict(model,sets['valid'],device,temporal),rows['valid'])
                stream = BytesIO()
                torch.save(dict(net={k:v.cpu() for k,v in model.state_dict().items()},
                                optimizer=optimizer.state_dict()),stream)
                # An interrupted write must not bind a half-written snapshot to an epoch.
                raw = stream.getvalue()
                torch.load(BytesIO(raw),map_location='cpu',weights_only=True)
                key = store(folder/(checksum(raw)+'.pt'),raw)
                entry = dict(epoch=epoch,sha=key,recipe=recipe,name=name,**scores)
                seal(marker,entry)
            history.append(entry)
            print(name,epoch,entry['early'],entry['hits'],round(monotonic()-started,1),flush=True)
        selected[name] = max(history,key=lambda x:(x['early'],x['located'],x['hits'],x['quality'],-x['epoch']))
    print('locked',seal(dest/'fit/selection.json',selected),flush=True)


if __name__=='__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('root',type=Path)
    ap.add_argument('dest',type=Path)
    ap.add_argument('train')
    ap.add_argument('valid')
    ap.add_argument('--device',choices=('mps','cpu'),required=True)
    args = ap.parse_args()
    fit(args.root,args.dest,vars(args),args.device)

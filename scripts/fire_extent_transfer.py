"""Out-of-state validation for paired post-fire satellite images, offline only."""
import argparse
import io
from pathlib import Path

import cv2
import numpy as np
import torch
from torch import nn

from scripts.fire_burn_extent import (INPUT, TRUTH, describe, load_array, measure, nbr,
                                      offsets_known, patches)
from scripts.fire_onset import fingerprint, lock, read, require

SEED = 4026


def features(pair):
    (pre, v1), (post, v2) = [nbr(x) for x in pair]
    valid = v1 & v2
    flags = valid.astype(np.float32)
    a,b,c,d = (np.log1p(band.astype(np.float32)/1000)
               for x in pair for band in np.moveaxis(x[...,:2],-1,0))
    change = pre-post
    bands = [a,b,c,d,c-a,d-b,pre,post,change]
    features = []
    for width in [11, 41]:
        # Only observed reflectances, never classifications, coordinates or perimeter geometry.
        def mean(x):
            return cv2.blur(x, (width,width),borderType=cv2.BORDER_CONSTANT)
        weight = np.maximum(mean(flags),1e-6)
        for band in [change,c-a,d-b,post]:
            features.append(mean(band*flags)/weight)
    for band in [change,c-a,d-b,post]:
        features.append(band-np.median(band[valid]))
    return valid, np.stack(bands+features,axis=-1)


def folds(rows):
    groups = {}
    for item in rows:
        state = item["record"]["fire_id"][:2]
        require(len(state)==2 and state.isalpha(), "Unknown state")
        groups.setdefault(state, []).append(item["key"])
    parts = [[] for _ in range(5)]
    for state in sorted(groups, key=lambda x:(-len(groups[x]),x)):
        min(parts,key=len).extend(groups[state])
    require(all(parts), "Too few states")
    return parts


def fit(samples, keys, n):
    x,y = (torch.from_numpy(np.concatenate([samples[k][i] for k in keys])) for i in (0,1))
    torch.manual_seed(SEED+n)
    mu = x.mean(0)
    std = x.std(0).clamp_min(.01)
    x = ((x-mu)/std).clamp(-6,6)
    net = nn.Sequential(nn.Linear(x.shape[-1],32),nn.SiLU(),
                        nn.Linear(32,16),nn.SiLU(),nn.Linear(16,1))
    opt = torch.optim.AdamW(net.parameters(), lr=.006)
    for epoch in range(14):
        for i in torch.randperm(len(y)).split(2048):
            loss = nn.functional.binary_cross_entropy_with_logits(net(x[i]).flatten(), y[i])
            opt.zero_grad()
            loss.backward()
            opt.step()
    model = dict(mean=mu.tolist(), std=std.tolist(),
                 parameters={k:v.tolist() for k,v in net.state_dict().items()})
    return model


@torch.no_grad()
def predict(model, pair):
    valid, x = features(pair)
    t = torch.from_numpy(x)
    t = ((t-torch.tensor(model['mean']))/torch.tensor(model['std'])).clamp(-6,6)
    p = model['parameters']
    for layer in ['0','2','4']:
        t = nn.functional.linear(t,torch.tensor(p[layer+'.weight']),torch.tensor(p[layer+'.bias']))
        if layer!='4':
            t = nn.functional.silu(t)
    logits = t[...,0].numpy()
    weights = valid.astype(np.float32)
    smoothed = cv2.blur(weights*np.clip(logits,-8,8),(7,7))/np.maximum(cv2.blur(weights,(7,7)),1e-6)
    return valid, patches(valid & (smoothed>=0))


def run(root):
    torch.set_num_threads(1)
    cv2.setNumThreads(1)
    items = {j["key"]:j for j in read(root/"inputs.json",INPUT) if offsets_known(root,j)}
    rows = [j for j in read(root/"labels.json",TRUTH) if j["usable"] and j["key"] in items]
    reference = {j["key"]:j for j in rows}
    parts = folds(rows)
    base = {d["key"]:d for d in read(root/"extent-boa-score.json")["records"] if d["verified"]}
    require(set(base)==set(reference), "Reference cohort differs")
    folder = root/"state-transfer"
    folder.mkdir(exist_ok=True,mode=0o700)
    lock(folder/"plan.json",dict(seed=SEED,parts=parts,source=INPUT,truth=TRUTH,
         code=fingerprint(Path(__file__).read_bytes()),
         dependencies=fingerprint((Path(__file__).parent/"fire_burn_extent.py").read_bytes())))

    def pair(k):
        return load_array(root,items[k],(2,512,512,3))

    def mask(k):
        return load_array(root,reference[k],(512,512))

    rng = np.random.default_rng(SEED)
    samples = {}
    for k in reference:
        valid,x = features(pair(k))
        y = mask(k)
        indices = np.concatenate([rng.choice(np.flatnonzero(valid & (y==value)),768)
                                  for value in (0,1)])
        samples[k] = (x.reshape(-1,x.shape[2])[indices],y.ravel()[indices].astype(np.float32))
    results = []
    for n,test in enumerate(parts):
        train = sorted(set(reference)-set(test))
        net = fit(samples,train,n)
        lock(folder/f"model-{n}.json",dict(train=train,model=net))
        predictions = []
        for k in test:
            valid, candidate = predict(net,pair(k))
            predictions.append((k, valid, candidate))
        lock(folder/f"out-{n}.json",
             {k:fingerprint(np.packbits(p).tobytes()) for k,_,p in predictions})
        for k,valid,candidate in predictions:
            results.append(dict(key=k,fold=n,learned=measure(candidate,valid,mask(k))))
        print(n,len(test),flush=True)
    summary = describe(results,"learned")
    summary["wins"] = {m:sum(row["learned"]["iou"]>base[row["key"]][m]["iou"] for row in results)
                       for m in ("relative","center")}
    summary["fold_iou"] = [describe([r for r in results if r["fold"]==n],"learned")["median_iou"]
                           for n in range(len(parts))]
    lock(folder/"score.json",dict(summary=summary,records=results))
    return summary


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root",type=Path)
    print(run(parser.parse_args().root))

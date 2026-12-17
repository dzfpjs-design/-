"""Score full sequences with frozen ranking weights before opening retrospective annotations."""
import argparse
import json
import os
from pathlib import Path

import numpy as np
import torch
from scripts import fire_feature_rank as fit, fire_feature_contrast as pool, fire_feature_maps as maps
from scripts.fire_plume_inputs import partition

PINS = {
    'train': '9baf59c190607a3c0fb4a0d0d652fd68fe1fae90c124fdffb6b67ba8776de8d0',
    'valid': 'bca4d4492dcebf86f1eea1b47d1e8c5157e7e6a9478cb3fcf22cf68d6827484d',
    'clear': '16e52317725f5d01562e42fef1219751586f47a99ac83acba7191a4942cea1da',
    'extra': 'dc0d023a210dc8fc9e9474ceed1e146fb7fc29ffc9a6c8c5b2636be0929726e4',
    'fresh': 'd4a7237f288dd96666f9349b17fe7ed863591bc8dcb3b97761953614f431b3e5',
    'timeline': '6b412412d6e2e82b04f7c508c05b0aa26b2443d6f1047e3feadb6785f2da6dc5',
    'watch': '1e1cfe92c3399c21fa114160e267082a526ce8d6a78a02d67b938b878a67dbb1',
}
WEIGHTS = {
    'appearance': '4d758a2f336ed1ae2e005a0515139124af1466d4b3e93588244afce8e912d7d7',
    'temporal': '85fc1f6d031901f1ca9270509803d8537746ed748118eadc7ba1d858063df981',
}
LIMITS = {'appearance': -1.068022386932373, 'temporal': -0.7169448303222656}


def ensemble(folder):
    torch.set_num_threads(4)
    torch.use_deterministic_algorithms(True)
    recipe=json.loads((folder/'rank/frozen.json').read_bytes())
    models={}
    for name in fit.MODES:
        if (recipe[name]['sha']!=WEIGHTS[name] or
                recipe[name]['calibration']['threshold']!=LIMITS[name]):
            raise ValueError('Expected frozen selection and cutoff')
        models[name]=fit.reload_model(folder/'rank'/(name+'.pt'),WEIGHTS[name])
    return models


def combine(scores,coords):
    """Pool nearby boxes at unit temperature. Extend each edge by its own standard deviation."""
    best=scores.argmax(dim=1)
    peak=coords[torch.arange(len(coords)),best]
    similar=fit.ious(coords,peak[:,None,:])>.1
    weights=scores.masked_fill(~similar,float('-inf')).softmax(dim=1).unsqueeze(-1)
    mean=(weights*coords).sum(1)
    var=(weights*(coords-mean[:,None]).square()).sum(1)
    estimate=mean+var.sqrt()*coords.new_tensor([-1,-1,1,1])
    if not torch.isfinite(estimate).all():
        raise ValueError('Empty box neighborhood')
    return peak,mean,estimate.clamp(0,1)


@torch.no_grad()
def score_batch(vectors, boxes, net):
    nets,mean,scale=net
    x=fit.normalize(torch.from_numpy(np.stack(vectors)).float(),mean,scale)
    pred=torch.stack([member(x) for member in nets]).mean(0)
    scores=pred[:,:,0]
    coords=fit.decode(torch.from_numpy(np.stack(boxes)),pred[:,:,1:])
    peak,vote,spread=combine(scores,coords)
    return [dict(score=s,peak=a,vote=b,spread=c) for s,a,b,c in zip(
        scores.max(1).values.tolist(),peak.tolist(),vote.tolist(),spread.tolist(),strict=True)]


def score_all(items,models):
    batch=[]
    out={}
    def flush():
        keys,vectors,boxes=zip(*batch,strict=True)
        for key in keys:
            if key in out:
                raise ValueError('Duplicate sample')
            out[key]={}
        for mode,net in models.items():
            for key,row in zip(keys,score_batch(vectors,boxes,net),strict=True):
                out[key][mode]=row
        batch.clear()
    for item in items:
        batch.append(item)
        if len(batch)==64:
            flush()
    if batch:
        flush()
    return out


def package(frames, predictions):
    rows=[]
    for seq in partition(frames):
        for record in pool.describe(seq):
            result=predictions.get(record['key'])
            if bool(result)!=bool(record['refs']):
                raise ValueError('Missing or unexpected history')
            rows.append(dict(**record,output=result))
    if len(predictions)!=sum(bool(r['refs']) for r in rows):
        raise ValueError('Extra predictions')
    return rows


def run(root,folder):
    models=ensemble(folder)
    for part,expected in PINS.items():
        groups=json.loads((folder/'contrast'/part/'index.json').read_bytes())['groups']
        raw=json.dumps([(g['sequence'],g['sha']) for g in groups],sort_keys=True,separators=(',',':')).encode()
        if maps.digest(raw)!=expected:
            raise ValueError('Feature sequence changed '+part)
    dest=folder/'replay'
    code=[maps.digest(Path(p).read_bytes()) for p in (__file__,maps.__file__,pool.__file__,fit.__file__)]
    plan=maps.seal(dest/'plan.json',dict(inputs=PINS,limits=LIMITS,weights=WEIGHTS,code=code,
        primary='temporal.spread',preserve='base',secondary=['peak','vote'],period=[0,60]))
    receipts={}
    for part in ['valid',*maps.SOURCES]:
        output=dest/(part+'.json')
        if not output.exists():
            detections=score_all(pool.load(root,folder,part),models)
            rows=package(maps.manifest(root,part),detections)
            maps.seal(output,dict(rows=rows,plan=plan))
        content=output.read_bytes()
        obj=json.loads(content)
        if obj['plan']!=plan:
            raise ValueError('Wrong plan')
        receipts[part]=maps.digest(content)
        print(part,len(obj['rows']),receipts[part],flush=True)
    print('frozen',maps.seal(dest/'frozen.json',dict(plan=plan,files=receipts)),flush=True)


if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('folder',type=Path)
    args=parser.parse_args()
    run(args.root,args.folder)

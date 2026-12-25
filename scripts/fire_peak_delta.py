"""Offline, past-only test of change at the same location under a frozen classifier."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import math
import os

from scripts import fire_peak_rank as rank
from scripts import fire_secondary_history as past, fire_semantic_local as local
from scripts.fire_semantic_inputs import require,store,load,digest

POLICY = dict(baseline_seconds=300,previous=4,nearest_seconds=120,minimum=2,
              third_peak=.05,minimum_rise=.10,live=False,training=False,acceptance=False)


def plan(cases,assignments):
    selected = {}
    for name,entries in past.timeline(cases).items():
        for i,(stamp,key,_) in enumerate(entries):
            earlier = [p for p in entries[max(0,i-POLICY['previous']):i]
                       if 0<stamp-p[0]<=POLICY['baseline_seconds']]
            if len(earlier)<POLICY['minimum'] or stamp-earlier[-1][0]>POLICY['nearest_seconds']:
                continue
            for rank_id,item in enumerate(assignments.get(key,[])):
                if sorted(item['values'])[-3]>=POLICY['third_peak']:
                    selected[f'{key}/{rank_id}'] = name,stamp,earlier
    return selected


def compare(current,prior):
    require(all(type(x) is float and math.isfinite(x) for x in [current,*prior]),'Bad score')
    return (len(prior)>=POLICY['minimum'] and max(prior)<=0.
            and current-max(prior)>max(POLICY['minimum_rise'],max(prior)-min(prior)))


def encode(root,work,out,pin):
    cases,_,_,assignments,_ = rank.read(root,work,out,pin)
    _,requests,_ = rank.frozen.transfer.sets(root,work)
    index = load(out/'local/scores.json',pin)
    protocol = load(out/'local/plan.json',index['plan'])
    manifest = load(out/'areas.json',protocol['proposals'])
    scheme = plan(cases,assignments)
    data = past.references(root,work,out/'proposals',manifest,requests,scheme)
    data.update(current=pin,policy=POLICY,code=digest(Path(__file__).read_bytes()),
                matcher=digest(Path(past.__file__).read_bytes()))
    # A valid older frame does not substitute for a missing recent view.
    data['recent'] = {key:any(link in data['history'][key] for link in
                       (key+'|'+origin for t,origin,_ in frames if stamp-t<=POLICY['nearest_seconds']))
                      for key,(_,stamp,frames) in scheme.items()}
    print('candidates',len(scheme),'references',len(data['requests']),
          'inputs',store(out/'prior.json',data))


def inputs(out,pin):
    data = load(out/'prior.json',pin)
    require(data['policy']==POLICY and data['code']==digest(Path(__file__).read_bytes())
            and data['matcher']==digest(Path(past.__file__).read_bytes()),'Changed comparison')
    return data


def infer(root,work,out,pin,previous,weights,device):
    import cv2,torch
    import numpy as np
    cv2.setNumThreads(1)
    torch.set_num_threads(6)
    _,head,training,_,_ = rank.frozen.inputs(root,work,previous)
    data = inputs(out,pin)
    frames = data['requests']
    keys = sorted(frames)
    with ThreadPoolExecutor(6) as pool:
        require(not local.distinct(root,root,out/'proposals',training,
                {v['sha']:v for v in frames.values()},pool),'Training photograph')
        embed = local.encoder(weights,device)
        blocks = {}
        for i in range(0,len(keys),128):
            subset = keys[i:i+128]
            path = out/'change'/f'{i:05d}.json'
            if not path.exists():
                values = local.features([frames[k] for k in subset],root,out/'proposals',embed,pool)
                scores = dict(zip(subset,(values@np.array(head['weights'])+head['bias']).tolist(),strict=True))
                store(path,dict(source=pin,device=device,scores=scores))
            token = digest(path.read_bytes())
            part = load(path,token)
            require(part['source']==pin and part['device']==device and sorted(part['scores'])==subset
                    and all(type(x) is float and math.isfinite(x) for x in part['scores'].values()),'Different run')
            blocks[path.name] = token
            print('history',i+len(subset),len(keys),flush=True)
    print('predictions',store(out/'changes.json',dict(source=pin,device=device,blocks=blocks)))


if __name__=='__main__':
    p = argparse.ArgumentParser()
    for name in ('root','work','out'):
        p.add_argument(name,type=Path)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument('--scores')
    g.add_argument('--prior')
    p.add_argument('--previous',type=Path)
    p.add_argument('--weights',type=Path)
    p.add_argument('--device',choices=['mps','cpu'],default='mps')
    a = p.parse_args()
    os.umask(0o077)
    paths = a.root.resolve(),a.work.resolve(),a.out.resolve()
    if a.scores:
        encode(*paths,a.scores)
    else:
        require(a.previous and a.weights,'Missing model inputs')
        (paths[2]/'change').mkdir(mode=0o700,exist_ok=True)
        infer(*paths,a.prior,a.previous.resolve(),a.weights.resolve(),a.device)

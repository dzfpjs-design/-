"""Evaluate a causal same-position background check for the auxiliary-only research branch."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timezone
import math
import os
from pathlib import Path

from generic_agents.smoke_detector import _decode
from generic_agents.smoke_sequence import SmokeFrame
from scripts import fire_semantic_local as local,fire_secondary_regions as regions
from scripts import fire_secondary_capture as capture,fire_secondary_score as trial
from scripts.fire_semantic_inputs import DAYS,digest,load,require,store

REGIONS = '9dc65a2be7ec69d052bc2c361c3f9f3f815cf0c896d240fcf5d8e33b413aa2ad'
POLICY = dict(age_seconds=120,previous_max=3,novel='at least one matching prior, all nonpositive',
              live=False,acceptance=False,training=False)


def timeline(cases):
    sequences = {}
    for name,rows in cases.items():
        if name.startswith(('camera/','days/')):
            view = 'fixed_days' if name.startswith('days/') else name
            items = sequences.setdefault(view,[])
            items.extend((v['stamp'],f'{name}/{i}',v['id']) for i,v in enumerate(rows))
    for entries in sequences.values():
        entries.sort()
        require(all(a[0]<b[0] for a,b in zip(entries,entries[1:])),'Duplicate exposure time')
    return sequences


def proposed(cases,manifest,values):
    result = {}
    for view,entries in timeline(cases).items():
        for i,(stamp,k,_) in enumerate(entries):
            if k not in values or not trial.modes(values[k],manifest['frames'][k]['crop'])['local_narrow']:
                continue
            prior = [v for v in entries[max(0,i-POLICY['previous_max']):i] if
                     0<stamp-v[0]<=POLICY['age_seconds']]
            result[k] = view,stamp,prior
    return result


def decide(items):
    # Missing context permits no new recommendation. It cannot cancel previous alarms or weak hints.
    require(all(type(v) is float and math.isfinite(v) for v in items),'Invalid baseline')
    return bool(items) and max(items)<=0.


def references(root,work,out,manifest,requests,plan):
    from generic_agents.smoke_fixed_view import camera_view,comparable_views
    from generic_agents import smoke_fixed_view
    import cv2
    cv2.setNumThreads(1)
    folder = root/'连续视频/网关逐帧复核/stills'
    ledger = load(folder/'sealed.json',DAYS)
    day = {}
    for file,token in ledger['parts'].items():
        require(Path(file).name==file,'Invalid control source')
        data = load(folder/file,token)
        require(data['plan']==ledger['plan'],'Different still archive')
        day.update({r['key']:r for r in data['rows']})

    pairs,features = {},{}
    for k,(feed,stamp,priors) in sorted(plan.items()):
        target = manifest['frames'][k]
        def sight(item,t):
            observation = SmokeFrame('research',feed,feed,item['sha'],datetime.fromtimestamp(t,timezone.utc),0.)
            return camera_view(observation,_decode(local.read(root,out,item)))
        current = sight(target,stamp)
        previous,views = {},[]
        for t,origin,uid in priors:
            item = requests[uid]
            if feed=='fixed_days':
                item = capture.encoded_photo(root,work,out,item,day[item['sha']])
            require(not item['file'].startswith('@/') or feed=='fixed_days','Different reference root')
            previous[t] = (origin,item)
            views.append(sight(item,t))
        matched = comparable_views(current,views)
        links = []
        for m in matched:
            epoch = int(m.observation.captured_at.timestamp())
            origin,item = previous[epoch]
            identity = k+'|'+origin
            features[identity] = dict(item,crop=target['crop'])
            links.append(identity)
        pairs[k] = links
    return dict(history=pairs,requests=features,source=digest(Path(smoke_fixed_view.__file__).read_bytes()))


def encode(root,work,out):
    manifest,_,_,cases,requests = regions.inputs(root,work,out)
    values,_ = regions.results(out,manifest,REGIONS)
    plan = proposed(cases,manifest,values)
    data = references(root,work,out,manifest,requests,plan)
    data.update(index=REGIONS,policy=POLICY,code=digest(Path(__file__).read_bytes()))
    print('requests',len(data['requests']),'targets',len(plan),'inputs',store(out/'history.json',data))


def infer(root,work,out,weights,pin,device):
    import torch
    import cv2
    import numpy as np
    torch.set_num_threads(6)
    cv2.setNumThreads(1)
    _,head,train,_,_ = regions.inputs(root,work,out)
    data = load(out/'history.json',pin)
    require(data['code']==digest(Path(__file__).read_bytes()) and data['policy']==POLICY
            and data['index']==REGIONS,'Changed history method')
    keys = sorted(data['requests'])
    with ThreadPoolExecutor(6) as pool:
        require(not local.distinct(root,root,out,train,data['requests'],pool),'History overlaps training data')
        embed = local.encoder(weights,device)
        vectors = local.features([data['requests'][k] for k in keys],root,out,embed,pool)
        scores = dict(zip(keys,(vectors@np.array(head['weights'])+head['bias']).tolist(),strict=True))
    print('sealed',store(out/'past-scores.json',dict(inputs=pin,device=device,scores=scores)))


def run(root,work,out,pin):
    manifest,_,_,cases,requests = regions.inputs(root,work,out)
    values,_ = regions.results(out,manifest,REGIONS)
    result = load(out/'past-scores.json',pin)
    data = load(out/'history.json',result['inputs'])
    plan = proposed(cases,manifest,values)
    binding = references(root,work,out,manifest,requests,plan)
    require(data['code']==digest(Path(__file__).read_bytes()) and data['policy']==POLICY
            and data['index']==REGIONS and all(data[k]==v for k,v in binding.items())
            and data['requests'].keys()==result['scores'].keys(),'Rebuilt history disagrees')
    decisions = {k:decide([result['scores'][i] for i in keys]) for k,keys in data['history'].items()}
    camera = trial.cameras(root,cases,manifest,values,decisions)['local_narrow']
    days = trial.controls(cases,manifest,values,decisions)['local_narrow']['days']
    summary = dict(plan=result['inputs'],results=pin,camera=camera,days=days,decisions=decisions,
                   unsupported=sum(not v for v in data['history'].values()),policy=POLICY,
                   scoring=digest(Path(trial.__file__).read_bytes()))
    print('scored',store(out/'history-result.json',summary))


if __name__=='__main__':
    parser = argparse.ArgumentParser()
    for name in ('root','work','out'):
        parser.add_argument(name,type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--encode',action='store_true')
    mode.add_argument('--inputs')
    mode.add_argument('--seal')
    parser.add_argument('--weights',type=Path)
    parser.add_argument('--device',choices=['cpu','mps'],default='mps')
    args = parser.parse_args()
    os.umask(0o077)
    paths = args.root.resolve(),args.work.resolve(),args.out.resolve()
    if args.encode:
        encode(*paths)
    elif args.inputs:
        require(args.weights is not None,'Need local image encoder')
        infer(*paths,args.weights.resolve(),args.inputs,args.device)
    else:
        run(*paths,args.seal)

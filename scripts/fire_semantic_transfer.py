"""Add confirmed nuisance proposals from separate training sites; never train on camera clocks."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import math
import os
from pathlib import Path

from scripts import fire_semantic_local as local, fire_semantic_probe as probe
from scripts import fire_semantic_local_score as details, fire_semantic_score as score
from scripts.fire_semantic_inputs import digest, load, require, store

HARD = '1e5438b0f5286b9b1af57a10346129b932be509a4b7f1ac40e6a6a251dd8545c'
POLICY = dict(classifier=local.RULE, hard='train-only sites, no val station',
              agreement=probe.RULES['secondary'], baseline=probe.RULES['detector'])


def split(records, requests, controls):
    train, val = set(), set()
    sites = {v['site'] for v in records if v['published_split']=='val'}
    index = {requests[r['id']]['sha']:r['id'] for r in controls}
    require(sites and len(index)==len(controls)==len(records) and index.keys()=={v['sha256'] for v in records},
            'Control photos do not match publisher manifest')
    for v in records:
        require(v['published_split'] in ('train','val') and v['truth']==0 and v['site']
                and v['label_basis']=='publisher_confirmed_no_smoke_v2_false_positive',
                'Need a confirmed negative with site and split')
        k = index[v['sha256']]
        if v['published_split']=='val':
            val.add(k)
        elif v['site'] not in sites and requests[k]['crop']:
            train.add(k)
    require(train and val.isdisjoint(train),'Invalid site split')
    return train,val


def sets(root,work):
    requests = load(work/'requests.json',probe.INPUT)
    ref = load(work/'reference.json',probe.LABEL)
    require(ref['input']==probe.INPUT,'Reference mismatch')
    cases = ref['cases']
    hard = load(root/'外部干扰/manifest.json',HARD)
    train,val = split(hard,requests,cases['hard/clear'])
    cases['hard/clear'] = [r for r in cases['hard/clear'] if r['id'] in val]
    keys = {r['id'] for rows in cases.values() for r in rows}
    require(keys.isdisjoint(train) and len(cases['hard/clear'])==len(val),'Training exposure in scoring')
    return cases,{k:requests[k] for k in sorted(keys)}, {k:requests[k] for k in sorted(train)}


def train_model(root,work,folder,device):
    import torch
    import transformers
    import cv2
    import PIL
    import numpy as np
    torch.set_num_threads(6)
    cv2.setNumThreads(1)
    dest = work/'transfer'
    dest.mkdir(mode=0o700,exist_ok=True)
    _,requests,hard = sets(root,work)
    original = root/'多机位校准与夜间核验-0123/外部训练'
    rows = load(original/'images.json',local.SOURCE)['rows']
    source = [dict(file=str(original.relative_to(root)/r['file']),sha=r['digest']) for r in rows]
    plan = store(dest/'plan.json',dict(policy=POLICY, source=local.SOURCE, hard=HARD, input=probe.INPUT,
                 code=[digest(Path(k).read_bytes()) for k in (__file__,local.__file__)], model=probe.REVISION,
                 files=probe.FILES, device=device, versions=[torch.__version__,transformers.__version__,
                 np.__version__,PIL.__version__,cv2.__version__]))
    print('plan',plan,flush=True)
    with ThreadPoolExecutor(6) as pool:
        exclude = local.distinct(root,root,work,source+list(hard.values()),requests,pool)
        training = local.sample([r for r in rows if r['digest'] not in exclude])
        negatives = [k for k in hard if hard[k]['sha'] not in exclude]
        require(negatives,'No disjoint negatives')
        print('training',len(training),len(negatives),'excluded',len(exclude),flush=True)
        embed = local.encoder(folder,device)
        a = local.features(training,original,work,embed,pool)
        b = local.features([hard[k] for k in negatives],root,work,embed,pool)
        y = [r['smoke'] for r in training]+[False]*len(b)
        weights,bias = local.fit(np.concatenate((a,b)),y)
        head = store(dest/'head.json',dict(plan=plan,training=training,hard=negatives,excluded=sorted(exclude),
                                          weights=weights.tolist(),bias=bias))
        print('head',head,flush=True)
        keys = [k for k,v in requests.items() if v['crop']]
        scores = {}
        for start in range(0,len(keys),128):
            group = keys[start:start+128]
            batch = local.features([requests[k] for k in group],root,work,embed,pool)
            name = f'{start:05d}.json'
            scores[name] = store(dest/name,dict(head=head,scores=dict(zip(group,(batch@weights+bias).tolist(),
                                                                          strict=True))))
            if start%1024==0:
                print('evaluated',start+len(group),len(keys),flush=True)
        print('sealed',store(dest/'index.json',dict(plan=plan,head=head,files=scores)),flush=True)


def score_model(root,work,seal):
    dest = work/'transfer'
    cases,requests,hard = sets(root,work)
    index = load(dest/'index.json',seal)
    plan = load(dest/'plan.json',index['plan'])
    expected = dict(policy=POLICY,source=local.SOURCE,hard=HARD,input=probe.INPUT,model=probe.REVISION,
                    files=probe.FILES,code=[digest(Path(k).read_bytes()) for k in (__file__,local.__file__)])
    require(all(plan.get(k)==v for k,v in expected.items()),'Different retraining plan')
    head = load(dest/'head.json',index['head'])
    rows = load(root/'多机位校准与夜间核验-0123/外部训练/images.json',local.SOURCE)['rows']
    training = local.sample([r for r in rows if r['digest'] not in head['excluded']])
    negatives = [k for k in hard if hard[k]['sha'] not in head['excluded']]
    used = {r['sha'] for r in training}|{hard[k]['sha'] for k in negatives}
    require(negatives and head['plan']==index['plan'] and head['training']==training and head['hard']==negatives
            and used.isdisjoint(r['sha'] for r in requests.values()) and len(head['weights'])==1536
            and all(type(v) is float and math.isfinite(v) for v in head['weights']+[head['bias']]),
            'Training overlap or invalid model')
    values = {k:dict(positive=False,value=None) for k in requests}
    keys = [k for k,v in requests.items() if v['crop']]
    batches = {f'{i:05d}.json':keys[i:i+128] for i in range(0,len(keys),128)}
    require(index['files'].keys()==batches.keys(),'Missing results')
    for name,group in batches.items():
        part = load(dest/name,index['files'][name])
        require(part['head']==index['head'] and sorted(part['scores'])==group,'Changed head or order')
        for k,v in part['scores'].items():
            require(type(v) is float and math.isfinite(v),'Invalid score')
            values[k] = dict(positive=v>local.RULE['cutoff'],value=v)
    meta = score.annotations(root,cases,requests)
    result = dict(seal=seal, head=index['head'], hard=len(negatives), training=len(training),
                  reference=probe.LABEL, boundary=score.BOUNDARY, proposals=len(keys),
                  evaluators=[digest(Path(k.__file__).read_bytes()) for k in (details,score)])
    for mode in ('local','agreement'):
        selected = {}
        for rows in cases.values():
            for r in rows:
                k = r['id']
                accept = values[k]['positive'] and (mode=='local' or r['secondary']>=POLICY['agreement'])
                require(k not in selected or selected[k]['positive']==accept,'Ambiguous duplicate decision')
                selected[k] = dict(values[k],positive=accept)
        data = score.evaluate(cases,requests,selected,meta,text_ranking=False)
        data.update(changes=details.changes(data['detail']),
                    candidates=details.opportunities(cases,requests,meta,selected),
                    centers=details.segmentation(root,cases,requests,selected))
        result[mode] = data
    print('scored',store(work/'transfer-result.json',result))


if __name__=='__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('root',type=Path)
    parser.add_argument('work',type=Path)
    parser.add_argument('--device',choices=['cpu','mps'],default='mps')
    choice = parser.add_mutually_exclusive_group(required=True)
    choice.add_argument('--weights',type=Path)
    choice.add_argument('--seal')
    args = parser.parse_args()
    os.umask(0o077)
    if args.weights:
        train_model(args.root.resolve(),args.work.resolve(),args.weights.resolve(),args.device)
    else:
        score_model(args.root.resolve(),args.work.resolve(),args.seal)

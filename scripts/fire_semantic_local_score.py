"""Replay the training-only local head, including position and review load."""
import argparse
import math
import os
from pathlib import Path

from scripts import fire_semantic_local as local, fire_semantic_score as score, fire_semantic_probe as probe
from scripts import fire_fesb as fesb
from scripts.fire_semantic_inputs import FESB, digest, load, require, store


def sealed(work, requests, seal):
    path = work/'local'
    index = load(path/'index.json',seal)
    plan = load(path/'plan.json',index['plan'])
    expected = dict(source=local.SOURCE, policy=local.RULE, model=probe.MODEL, revision=probe.REVISION,
                    files=probe.FILES, input=probe.INPUT, code=digest(Path(local.__file__).read_bytes()))
    require(all(plan.get(k)==v for k,v in expected.items()),'Wrong learning plan')
    head = load(path/'head.json',index['head'])
    require(head['plan']==index['plan'] and len(head['weights'])==1536 and
            all(type(x) is float and math.isfinite(x) for x in head['weights']+[head['bias']]),
            'Invalid classifier')
    keys = sorted(k for k,v in requests.items() if v['crop'])
    batches = {f'{i:05d}.json':keys[i:i+128] for i in range(0,len(keys),128)}
    require(index['files'].keys()==batches.keys(),'Wrong set of result files')
    result = {k:dict(positive=False,value=None) for k in requests}
    for name, group in batches.items():
        part = load(path/name,index['files'][name])
        require(part['head']==index['head'] and sorted(part['scores'])==group,'Different head or proposals')
        for k,v in part['scores'].items():
            require(type(v) is float and math.isfinite(v),'Invalid classifier score')
            result[k] = dict(positive=v>local.RULE['cutoff'],value=v)
    return result,head,dict(seal=seal, plan=index['plan'], head=index['head'], crops=len(keys),
                            requests=len(requests), versions=plan['versions'], device=plan['device'])


def changes(detail):
    result = {}
    for m in ('primary','temporal'):
        base = [v['methods'][m] for v in detail.values()]
        new = [v['methods'][m+'_plus'] for v in detail.values()]
        def count(key):
            return {key:dict(gained=sum(b[key] and not a[key] for a,b in zip(base,new,strict=True)),
                             lost=sum(a[key] and not b[key] for a,b in zip(base,new,strict=True)))}
        result[m] = {}
        for k in ('at_r','at_r_iou50','clean_iou50','prior','clean_r60'):
            result[m].update(count(k))
        require(not result[m]['at_r']['lost'] and not result[m]['at_r_iou50']['lost'],
                'Lost existing evidence')
    return result


def opportunities(cases, requests, meta, values):
    data = []
    for key,item in meta.items():
        if not item['refs']:
            continue
        row, = [r for r in cases[key] if r['onset']==0]
        box = requests[row['id']]['crop']
        flags = score.decide(row,values[row['id']])
        aligned = any(score.iou(box,b)>=.5 for b in item['refs'])
        data.append(dict(proposal=bool(box),aligned=aligned,**flags))
    result = dict(labelled=len(data), proposals=sum(d['proposal'] for d in data),
                  aligned=sum(d['aligned'] for d in data))
    for m in ('primary','temporal'):
        pending = [d for d in data if d['proposal'] and not d[m]]
        result[m] = dict(pending=len(pending), recoverable=sum(d['aligned'] for d in pending),
                         added=sum(d[m+'_plus'] for d in pending),
                         correct=sum(d[m+'_plus'] and d['aligned'] for d in pending))
    return result


def segmentation(root,cases,requests,values):
    result = {}
    for name,pin in FESB.items():
        if name=='NoSmoke1':
            continue
        rows = cases['mask/'+name]
        refs = load(root/'独立分割'/(name+'.json'),pin)['rows']
        points = []
        for row,ref,(i,raw,bmp) in zip(rows,refs,fesb.archive(root/'事故核对/候选次源',name),strict=True):
            item = requests[row['id']]
            require(i==ref['frame']==row['frame'] and digest(raw)==ref['jpeg']==item['sha'] and
                    digest(bmp)==ref['bmp'],'Wrong mask pairing')
            mask = fesb.truth(bmp)
            require(bool(mask.any())==row['smoke'],'Wrong mask label')
            if not row['smoke']:
                continue
            target = fesb.locate(mask,row['primary'],item['crop'])
            flags = score.decide(row,values[row['id']])
            points.append({m:bool(v and target['center']) for m,v in flags.items()})
        result[name] = dict(marked=score.control(points,points),first_three=score.control(points[:3],points[:3]))
    return result


def run(root,work,seal):
    requests = load(work/'requests.json',probe.INPUT)
    ref = load(work/'reference.json',probe.LABEL)
    require(ref['input']==probe.INPUT,'Different evaluation data')
    cases = ref['cases']
    values,head,info = sealed(work,requests,seal)
    source = load(root/'多机位校准与夜间核验-0123/外部训练/images.json',local.SOURCE)
    training = local.sample([r for r in source['rows'] if r['digest'] not in head['excluded']])
    require(head['training']==training and {r['sha'] for r in training}.isdisjoint(
            r['sha'] for r in requests.values()),'Changed training set or repeated photograph')
    meta = score.annotations(root,cases,requests)
    data = score.evaluate(cases,requests,values,meta,text_ranking=False)
    data.update(info=info, reference=probe.LABEL, training=len(training), marked=sum(r['smoke'] for r in training),
                changes=changes(data['detail']), candidates=opportunities(cases,requests,meta,values),
                centers=segmentation(root,cases,requests,values),
                evaluators=[digest(Path(f).read_bytes()) for f in (__file__,score.__file__)])
    print('scored',store(work/'local-result.json',data))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('root',type=Path)
    parser.add_argument('work',type=Path)
    parser.add_argument('--seal',required=True)
    args = parser.parse_args()
    os.umask(0o077)
    run(args.root.resolve(),args.work.resolve(),args.seal)

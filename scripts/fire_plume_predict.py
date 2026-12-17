"""Read only imagery and timestamps until each model's outputs are sealed."""
import argparse
from pathlib import Path
from statistics import median

import cv2
import numpy as np
import torch

from scripts import fire_plume_inputs as data, fire_plume_model as model
from scripts.fire_fine_data import manifest
from scripts.fire_onset import read, lock, require, serialize, fingerprint
from scripts.fire_onset_rank import iou
from scripts.fire_plume_train import frozen, index, infer, calibrate


SCALES = [(512,352),(768,512),(1024,672),(1440,960)]


def expand(box, factor):
    l,t,r,b = box
    w,h = (r-l)*(factor-1)*.5,(b-t)*(factor-1)*.5
    return [max(0.,l-w),max(0.,t-h),min(1.,r+w),min(1.,b+h)]


def matches(a,b):
    if iou(a,b)>=.15:
        return True
    def center(b):
        return ((b[0]+b[2])*.5,(b[1]+b[3])*.5)
    x,y = center(a)
    u,v = center(b)
    return b[0]<=x<=b[2] and b[1]<=y<=b[3] and a[0]<=u<=a[2] and a[1]<=v<=a[3]


def combine(entries):
    """Prefer support at multiple resolutions, without using a later image."""
    require(len(entries)==2*len(SCALES),'Incomplete multi-resolution inputs')
    candidates = []
    for e in entries:
        per_scale = []
        for scale in range(len(SCALES)):
            paired = entries[2*scale:2*scale+2]
            proposals = [q for q in paired if matches(q['box'],e['box'])]
            if not proposals:
                continue
            per_scale.append(max(proposals,key=lambda q:q['score']))
        best = sorted(per_scale,key=lambda v:v['score'],reverse=True)
        # The runner-up always comes from a different resolution.
        score = .5*(best[0]['score']+(best[1]['score'] if len(best)>1 else -8.))
        score += .25*(len(best)-2)
        box = [median(c) for c in zip(*(v['box'] for v in best[:3]))]
        candidates.append(dict(score=score,box=box,support=len(best)))
    return max(candidates,key=lambda v:v['score'])


def ensembles(net, batch, device):
    proposals = [[] for _ in batch]
    for width,height in SCALES:
        images = [cv2.resize(x,(width,height),interpolation=cv2.INTER_LINEAR) for x in batch]
        for flip in (False, True):
            outputs = infer(net,[x[:,::-1] if flip else x for x in images],device)
            for dest,output in zip(proposals,outputs):
                if flip:
                    a,b,c,d = output['box']
                    output['box'] = [1-c,b,1-a,d]
                dest.append(output)
    return [dict(single=values[4],fused=combine(values)) for values in proposals]


def images_only(records):
    return [{k:r[k] for k in ('file','size','stamp','digest','site','group')} for r in records]


def forecast(cache, rows, out, device, model_dir):
    cv2.setNumThreads(1)
    spec = frozen(model_dir)
    entries = index(cache,rows)
    protocol = dict(weights=spec['sha'],code=data.file_sha(Path(__file__)),device=device,
                    version=str(torch.__version__),sequence=fingerprint(serialize(rows)),
                    cache=data.file_sha(cache/'index.json'))
    out.mkdir(mode=0o700,parents=True,exist_ok=True)
    lock(out/'run.json',protocol)
    net = model.Head().to(device)
    net.load_state_dict(torch.load(model_dir/spec['weights'],map_location='cpu',weights_only=True))
    result = []
    for idx in range(0,len(entries),36):
        chunk = entries[idx:idx+36]
        identity = fingerprint(serialize([protocol,chunk]))
        section = out/(str(idx)+'.json')
        if section.exists():
            ready = read(section)
            require(ready['id']==identity and ready['checksum']==fingerprint(serialize(ready['results'])),
                    'Changed prediction batch')
            outputs = ready['results']
        else:
            chosen = [data.load(cache,r) for r in chunk if r['state']=='ok']
            answers = iter(ensembles(net,chosen,device)) if chosen else iter(())
            outputs = [dict(key=r['key'],stamp=r['stamp'],group=r['group'],state=r['state'],
                            prediction=next(answers) if r['state']=='ok' else None) for r in chunk]
            lock(section,dict(id=identity,checksum=fingerprint(serialize(outputs)),results=outputs))
        require(len(outputs)==len(chunk) and all(o['key']==e['key'] for o,e in zip(outputs,chunk)),
                'Missing prediction')
        result.extend(outputs)
        if idx%180==0:
            print(out.name,len(result),len(entries),flush=True)
    record = dict(run=fingerprint(serialize(protocol)),results=result,sha=fingerprint(serialize(result)))
    lock(out/'predictions.json',record)
    return result


def calibration(rows, results):
    require(len(rows)==len(results),'Validation length')
    pairs = []
    for r,o in zip(rows,results):
        require(r['digest']==o['key'] and r['stamp']==o['stamp'] and r['group']==o['group'],
                'Mismatched validation row')
        if o['prediction'] and (r.get('box') or r['t']<0):
            pairs.append((r,o['prediction']))
    plan = {}
    for method in ('single','fused'):
        experiments = []
        for scale in (1.,1.25,1.5,1.75,2.):
            predictions = [dict(score=p[method]['score'],box=expand(p[method]['box'],scale))
                           for r,p in pairs]
            report = calibrate([r for r,p in pairs],predictions)
            experiments.append(dict(**report,scale=scale))
        plan[method] = max(experiments,key=lambda r:r['utility'])
    return plan


def apply(rule, output, method):
    if not output:
        return None
    point = output[method]
    if point['score']>rule[method]['limit']:
        return expand(point['box'],rule[method]['scale'])
    return None


def checked_plan(model_dir):
    plan = read(model_dir/'rule.json')
    require(plan['model']==frozen(model_dir)['sha'] and plan['code']==data.file_sha(Path(__file__)),
            'Wrong model or calibration protocol')
    return plan


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('cache',type=Path)
    parser.add_argument('folder',type=Path)
    parser.add_argument('part',choices=('valid','timeline','fresh'))
    parser.add_argument('--device',choices=('mps','cpu'),default='cpu')
    args = parser.parse_args()
    history = args.root/'烟羽专用训练/history'
    if args.part=='valid':
        source = manifest(history,'valid')
        rows = images_only(source)
    else:
        policy = checked_plan(args.folder)
        source = (manifest(history,'timeline') if args.part=='timeline' else
                  read(args.root/'新增序列/hpwren/inputs.json'))
        rows = images_only(source)
        used = {f['digest'] for key in ('train','valid') for f in manifest(history,key)}
        require(not used.intersection(x['digest'] for x in rows),'Frame copied from development data')
    answers = forecast(args.cache/args.part,rows,args.folder/args.part,args.device,args.folder)
    if args.part=='valid':
        policy = dict(model=frozen(args.folder)['sha'],code=data.file_sha(Path(__file__)),
                      validation=fingerprint(serialize(answers)),rules=calibration(source,answers))
        lock(args.folder/'rule.json',policy)
        print(policy['rules'])

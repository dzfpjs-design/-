"""Score actual auxiliary boxes with the previously frozen two-scale model. No model training."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import math
import os
from pathlib import Path
from time import perf_counter

from scripts import fire_secondary_capture as capture, fire_semantic_local as local
from scripts import fire_semantic_transfer as transfer, fire_semantic_probe as probe
from scripts.fire_semantic_inputs import digest, load, require, store

EXPOSURES = '54190a014f1a9ece9db53ebbcad21bfba49fe4daf5a5cc10b3e1d9d1c8ebcf73'
BLOCK = 128


def inputs(root,work,out):
    manifest = load(out/'exposures.json',EXPOSURES)
    require(manifest['model']==capture.TRANSFER and manifest['policy']==capture.RULES
            and manifest['code']==digest(Path(capture.__file__).read_bytes()) and not manifest['missing'],
            'Different region selection')
    path = work/'transfer'
    index = load(path/'index.json',capture.TRANSFER)
    head = load(path/'head.json',index['head'])
    plan = load(path/'plan.json',index['plan'])
    require(head['plan']==index['plan'] and plan['files']==probe.FILES and plan['model']==probe.REVISION
            and plan['policy']==transfer.POLICY and plan['source']==local.SOURCE and plan['hard']==transfer.HARD
            and plan['code']==[digest(Path(m.__file__).read_bytes()) for m in (transfer,local)]
            and len(head['weights'])==1536 and all(type(x) is float and math.isfinite(x)
                                                   for x in head['weights']+[head['bias']]),'Wrong classifier')
    cases,requests,hard = transfer.sets(root,work)
    source = root/'多机位校准与夜间核验-0123/外部训练'
    train = [dict(v,file=str(source.relative_to(root)/v['file'])) for v in head['training']]
    train.extend(hard[k] for k in head['hard'])
    require(len(train)==194 and {z['sha'] for z in train}.isdisjoint(v['sha'] for v in
            manifest['frames'].values()),'Training exposure in test')
    return manifest,head,train,cases,requests


def identity():
    return dict(proposals=EXPOSURES,head=capture.TRANSFER,block=BLOCK,
                code=digest(Path(__file__).read_bytes()),policy=capture.RULES)


def batches(manifest):
    keys = sorted(manifest['frames'])
    return {f'{i:05d}.json':keys[i:i+BLOCK] for i in range(0,len(keys),BLOCK)}


def validate(part,pin,group):
    require(part['run']==pin and sorted(part['scores'])==group and
            all(type(v) is float and math.isfinite(v) for v in part['scores'].values())
            and type(part['seconds']) is float and math.isfinite(part['seconds']) and part['seconds']>0,
            'Wrong region results, timing or run')


def results(out,manifest,pin):
    folder = out/'regions'
    index = load(folder/'index.json',pin)
    plan = load(folder/'plan.json',index['run'])
    blocks = batches(manifest)
    require(plan['task']==identity() and blocks.keys()==index['blocks'].keys(),'Wrong plan or coverage')
    values,seconds = {},0.
    for name,group in blocks.items():
        part = load(folder/name,index['blocks'][name])
        validate(part,index['run'],group)
        values.update(part['scores'])
        seconds += part['seconds']
    return values,seconds


def run(root,work,out,weights,device):
    import cv2
    import torch
    import numpy as np
    import PIL
    import transformers
    cv2.setNumThreads(1)
    torch.set_num_threads(6)
    manifest,head,train,_,_ = inputs(root,work,out)
    frames = manifest['frames']
    folder = out/'regions'
    folder.mkdir(exist_ok=True,mode=0o700)
    pin = store(folder/'plan.json',dict(task=identity(),device=device,versions=[cv2.__version__,
                torch.__version__,np.__version__,PIL.__version__,transformers.__version__]))
    print('plan',pin,'exposures',len(frames),flush=True)
    with ThreadPoolExecutor(6) as pool:
        matches = local.distinct(root,root,out,train,frames,pool)
        require(not matches,'Similarity to training material needs review')
        predict = local.encoder(weights,device)
        blocks = {}
        for name,group in batches(manifest).items():
            path = folder/name
            marker = path.with_suffix('.sha')
            if marker.exists():
                sha = marker.read_text()
            else:
                start = perf_counter()
                x = local.features([frames[k] for k in group],root,out,predict,pool)
                scores = dict(zip(group,(x@np.array(head['weights'])+head['bias']).tolist(),strict=True))
                part = dict(run=pin,scores=scores,seconds=perf_counter()-start)
                if path.exists():
                    import json
                    old = json.loads(path.read_bytes())
                    require(old['scores']==scores and old['run']==pin,'Interrupted prediction differs')
                    part = old
                validate(part,pin,group)
                sha = store(path,part)
                temp = marker.with_suffix('.pending')
                temp.write_text(sha)
                os.replace(temp,marker)
            validate(load(path,sha),pin,group)
            blocks[name] = sha
            if len(blocks)%6==1:
                print('completed blocks',len(blocks),flush=True)
    print('sealed',store(folder/'index.json',dict(run=pin,blocks=blocks)),flush=True)


if __name__=='__main__':
    parser = argparse.ArgumentParser()
    for name in ('root','work','out','weights'):
        parser.add_argument(name,type=Path)
    parser.add_argument('--device',choices=['mps','cpu'],default='mps')
    args = parser.parse_args()
    os.umask(0o077)
    run(args.root.resolve(),args.work.resolve(),args.out.resolve(),args.weights.resolve(),args.device)

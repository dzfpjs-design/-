"""Locked blind predictions on development-excluded dates and new continuous footage."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path

import numpy as np
import torch

from scripts import fire_motion_train as fit,fire_motion_frames as clips
from scripts.fire_onset import read,require,fingerprint,serialize

PARTS=(*clips.maps.SOURCES,*clips.shift.PARTS,'reserved')
SELECTED='7b3a2135946eb6ceb12a8feded9d0fd3b0383070a685f5d31afafcf9051b4398'
TRIALS=('ordered','reversed','static')
STRIDE=144


def variants(batch):
    """Same current scene. Reverse innovations or suppress them; neither uses future pixels."""
    forward=np.stack(batch)
    reverse=forward.copy()
    reverse[:,:,:,:10]=forward[:,:,:,[8,9,6,7,4,5,2,3,0,1]]
    still=forward.copy()
    still[:,:,:,:10]=128
    return forward,reverse,still


def check(inputs,items):
    for record,item in zip(inputs,items,strict=True):
        require(item['key']==record['key'] and item['state']==record['state'],'Out of order')
        require(set(item['scores'])==(set(TRIALS) if record['state']=='ok' else set()),'Missing results')
        for result in item['scores'].values():
            a,b,c,d=result['box']
            require(np.isfinite(result['score']) and 0<=a<c<=1 and 0<=b<d<=1,'Invalid prediction')


def recipe(root,device):
    home=root/clips.HOME
    selection=read(home/'fit/selected.json',SELECTED)
    return dict(chosen=SELECTED,cutoff=selection['calibration']['cutoff'],device=device,
                code=clips.source.file_sha(Path(__file__)),tests=list(TRIALS),batch=6,
                source={p:clips.source.file_sha(home/p/'index.json') for p in PARTS})


def disjoint(a,b):
    require(not any(x & y for x,y in zip(a,b,strict=True)),'Shared data between tuning and evaluation')


@torch.inference_mode()
def chunk(folder,records,model,device,pool):
    result=[dict(key=r['key'],state=r['state'],scores={}) for r in records]
    valid=[i for i,r in enumerate(records) if r['state']=='ok']
    for begin in range(0,len(valid),6):
        ids=valid[begin:begin+6]
        batch=list(pool.map(lambda i:clips.load(folder,records[i]),ids))
        for name,x in zip(TRIALS,variants(batch),strict=True):
            output=fit.net.head.peaks(model(fit.net.tensor(x,device)))
            for i,pred in zip(ids,output,strict=True):
                result[i]['scores'][name]=pred
    return result


def run(root,device):
    torch.set_num_threads(2)
    home=root/clips.HOME
    spec=recipe(root,device)
    folder=home/'replay'
    signature=clips.maps.seal(folder/'plan.json',spec)
    model,cut=fit.load(root,device)
    require(cut==spec['cutoff'],'Changed threshold')
    train=fit.identities(sum((clips.read(root,p)[0] for p in fit.PARTS),[]))
    seen=set()
    for p in PARTS:
        rows,records=clips.read(root,p)
        population=fit.identities(rows)
        disjoint(train,population)
        require(not (seen & population[1]),'Repeated evaluation frame')
        seen.update(population[1])
    with ThreadPoolExecutor(7) as pool:
        for p in PARTS:
            _,entries=clips.read(root,p)
            results=[]
            for i in range(0,len(entries),STRIDE):
                batch=entries[i:i+STRIDE]
                target=folder/p/(str(i)+'.json')
                if target.exists():
                    checkpoint=read(target)
                    results_i=checkpoint['rows']
                    require(checkpoint['plan']==signature and checkpoint['digest']==fingerprint(serialize(results_i)),
                            'Stale checkpoint')
                else:
                    results_i=chunk(home/p,batch,model,device,pool)
                    clips.maps.seal(target,dict(plan=signature,rows=results_i,digest=fingerprint(serialize(results_i))))
                check(batch,results_i)
                results.extend(results_i)
                print(p,len(results),len(entries),flush=True)
            print(p,clips.maps.seal(folder/(p+'.json'),dict(plan=signature,rows=results)),flush=True)


if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('--device',default='mps',choices=('mps','cpu'))
    args=parser.parse_args()
    run(args.root.resolve(),args.device)

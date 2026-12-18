"""Lock operating points from held-out sites, then apply on independent image archives."""
import argparse
from collections import Counter
import math
from pathlib import Path
import os

import numpy as np
import torch
from scripts import fire_native_fit as fit
from scripts.fire_onset import require,read,fingerprint
from scripts.fire_onset_rank import iou

WEIGHTS='445e9e27ae7c372c993b8f3179a14045ebc90fd8d336094ced39f358ece99a83'
BRANCHES=('static','sequence','motion')
LIMITS={'conservative':0,'review':3}
camera=fit.camera


def models(root):
    folder=root/camera.HOME
    info=read(folder/'weights.json',WEIGHTS)
    require(read(folder/'recipe.json',info['recipe'])==fit.plan(root),'Native model input changed')
    networks={}
    for method in fit.METHODS:
        params=fit.restore(folder/method,info['weights'][method],info['recipe'],method)
        require(params['epoch']==fit.EPOCHS,'Wrong round')
        model=fit.Native(method)
        model.load_state_dict(params['state'])
        networks[method]=model.to('mps').eval()
    return networks


def peak(meta,vals,motion_only=False):
    best=None
    for prop,vector in zip(meta['regions'],vals,strict=True):
        motion=prop['method']=='motion'
        if motion_only and not motion:
            continue
        weight=.01 if motion else min(.98,max(.005,prop['score']))
        value=float(vector[0])+.7*math.log(weight/(1-weight))
        box=fit.scaled(prop['rect'],vector[1:].tolist())
        if box and (best is None or value>best['value']):
            best=dict(value=value,box=box,source=prop['method'])
    return best


@torch.inference_mode()
def infer(networks,items):
    batch=[]
    def process():
        crops=[imgs for m,imgs in batch if len(imgs)]
        if crops:
            x=fit.tensor(np.concatenate(crops)[:,:,6:90,6:90].copy(),'mps')
            outputs={k:model(x).cpu().numpy() for k,model in networks.items()}
            require(all(np.isfinite(a).all() for a in outputs.values()),'Invalid regression')
        offset=0
        for m,imgs in batch:
            count=len(imgs)
            scores=dict.fromkeys(BRANCHES)
            if count:
                for k,y in outputs.items():
                    scores[k]=peak(m,y[offset:offset+count])
                scores['motion']=peak(m,outputs['sequence'][offset:offset+count],True)
            yield dict(key=m['key'],status=m['status'],scores=scores)
            offset+=count
    for meta,imgs in items:
        batch.append((meta,imgs))
        if len(batch)==16:
            yield from process()
            batch.clear()
    if batch:
        yield from process()


def limits(calibration,candidates):
    controls=[s['scores'] for (t,_,_),s in zip(calibration,candidates,strict=True) if not t.get('box')]
    out={}
    for key in BRANCHES:
        values=sorted([x[key]['value'] for x in controls if x[key]],reverse=True)
        require(len(values)>max(LIMITS.values()),'Missing negative controls')
        out[key]={name:values[n] for name,n in LIMITS.items()}
    return out


def decision(scores,branch,limit):
    r=scores[branch]
    if r and r['value']>limit:
        return r['box']


def validation(data,records,cut):
    result={}
    for key,rules in cut.items():
        for name,limit in rules.items():
            tally=Counter()
            for (tag,meta,_),s in zip(data,records,strict=True):
                require(meta['key']==s['key'],'Shifted control')
                b=decision(s['scores'],key,limit)
                if not tag.get('box'):
                    tally['controls']+=1
                    tally['flagged']+=int(bool(b))
                    continue
                t=tag['box']
                hit=b and iou(b,t)>=.5
                tally['labelled']+=1
                tally['located']+=int(bool(hit))
                if tag['t']<=60:
                    tiny=min((t[2]-t[0])*1024,(t[3]-t[1])*672)<16
                    tally['early']+=1
                    tally['hit']+=int(bool(hit))
                    tally['tiny']+=int(tiny)
                    tally['tiny_hit']+=int(bool(tiny and hit))
            result[key+'_'+name]=dict(tally)
    return result


def calibrate(root,nets):
    sample=fit.datasets(root)['calibration']
    rows=list(infer(nets,((meta,x) for _,meta,x in sample)))
    cut=limits(sample,rows)
    stats=validation(sample,rows,cut)
    print({k:(v['flagged'],v['hit'],v['tiny_hit'],v['located']) for k,v in stats.items()})
    directory=root/camera.HOME
    pin=camera.clips.maps.seal(directory/'held.json',dict(weights=WEIGHTS,rows=rows))
    return camera.clips.maps.seal(directory/'protocol.json',dict(inputs=pin,limits=cut,weights=WEIGHTS,stats=stats,
                                  code=fingerprint(Path(__file__).read_bytes())))


def replay(root,nets,pin,sources):
    folder=root/camera.HOME
    config=read(folder/'protocol.json',pin)
    require(config['code']==fingerprint(Path(__file__).read_bytes()) and config['weights']==WEIGHTS,
            'Wrong protocol')
    hashes={}
    for part in (*camera.EVENTS,*camera.DAYS):
        path=folder/part/'scores.json'
        if not path.exists():
            rows=list(infer(nets,camera.loaded(root,part,sources[part])))
            camera.clips.maps.seal(path,dict(protocol=pin,source=sources[part],rows=rows))
        rec=read(path)
        require((rec['source'],rec['protocol'])==(sources[part],pin),'Unrelated previous inference')
        data=camera.loaded(root,part,sources[part],False)
        for s,(m,_) in zip(rec['rows'],data,strict=True):
            require(s['key']==m['key'] and s['status']==m['status'],'Wrong record order')
        hashes[part]=fingerprint(path.read_bytes())
        print(part,Counter(s['status'] for s in rec['rows']),flush=True)
    return camera.clips.maps.seal(folder/'outputs.json',dict(protocol=pin,files=hashes))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('root',type=Path)
    parser.add_argument('--replay',nargs=2,metavar=('protocol','inputs'))
    args=parser.parse_args()
    os.umask(0o077)
    torch.set_num_threads(2)
    root=args.root.resolve()
    nets=models(root)
    if args.replay:
        pin,sha=args.replay
        print(replay(root,nets,pin,read(root/camera.HOME/'inputs.json',sha)))
    else:
        print(calibrate(root,nets))

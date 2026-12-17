"""Prediction without label access. Agreement is calibrated only on training/validation controls."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import time
import cv2
import numpy as np
import torch

from scripts.fire_fine_data import load, manifest, PINS, WIDTH, HEIGHT
from scripts.fire_fine_train import prepare, protocol
from scripts.fire_history_features import overlap
from scripts.fire_history_views import peaks, fingerprint
from scripts.fire_pair_data import freeze
from scripts.fire_pair_model import PlumeNet
from scripts.fire_pair_train import digest
from scripts.fire_localization import normalize

SCALES = ((1024,640,False),(1536,960,False),(WIDTH,HEIGHT,True))


def seal(output,device):
    winner = json.loads((output/'selected.json').read_bytes())
    path = output/winner['file']
    if (not path.resolve().is_relative_to(output.resolve()) or digest(path)!=winner['sha256']
            or json.loads((output/'protocol.json').read_bytes())!=protocol(device)):
        raise ValueError('Prediction configuration changed')
    sources = ['fire_fine_predict','fire_history_features','fire_history_views']
    version = dict(sources={k:digest(Path(__file__).with_name(k+'.py')) for k in sources},
                   model=digest(path),scales=[list(s) for s in SCALES])
    return version,path


def candidates(heads):
    """Cluster independent scale estimates. One vote per scale, return one evaluation decision."""
    if len(heads)!=len(SCALES):
        raise ValueError('Missing scale')
    flat = [p for h in heads for p in h]
    if not flat:
        return []
    coords = np.array([normalize(p[1:]) for p in flat])
    scores = np.array([p[0] for p in flat])
    if not np.isfinite(scores).all() or np.any(scores<0) or np.any(scores>1):
        raise ValueError('Invalid likelihood')
    shared = overlap(coords,coords)
    starts = np.cumsum([0]+[len(h) for h in heads])
    proposals = []
    for index in range(len(flat)):
        ids = []
        for a,b in zip(starts,starts[1:]):
            order = np.flatnonzero(shared[index,a:b]>=.30)+a
            if len(order):
                ids.append(int(order[np.argmax(scores[order]*shared[index,order])]))
        wt = scores[ids]
        box = np.average(coords[ids],axis=0,weights=np.maximum(wt,.0001)**2).tolist()
        # A single-scale detection cannot carry the full consensus score.
        score = float(.27*max(wt)+.73*sum(wt)/len(SCALES))
        proposals.append(dict(score=score,box=box,votes=len(ids)))
    proposals.sort(key=lambda x:-x['score'])
    return proposals


def measured(net, images, device):
    heads = [[] for _ in images]
    with torch.inference_mode():
        for width,height,flip in SCALES:
            array = np.stack([cv2.resize(img,(width,height),interpolation=cv2.INTER_LINEAR)
                              if width!=WIDTH else img for img in images])
            if flip:
                array = array[:,:,::-1].copy()
            raw = net(prepare(array,device)).cpu().numpy()
            for row,matrix in zip(heads,raw,strict=True):
                boxes = peaks(matrix)
                if flip:
                    boxes = [[s,1-r,t,1-l,b] for s,l,t,r,b in boxes]
                row.append(boxes)
    return heads


def infer(root, rows, path, device, directory):
    net=PlumeNet()
    net.load_state_dict(torch.load(path,map_location='cpu',weights_only=True))
    net.eval().to(device)
    start=time.monotonic()
    data=load(root,rows)
    print('frames',dict(Counter(r[2] for r in data)),'read',round(time.monotonic()-start,2),flush=True)
    frames=[row for row in data if row[-1] is not None]
    predictions={}
    directory.mkdir(parents=True,exist_ok=True,mode=0o700)
    begin=time.monotonic()
    for i in range(0,len(frames),4):
        batch=frames[i:i+4]
        keys=[row[0]['digest'] for row in batch]
        cache=directory/(fingerprint(keys)+'.json')
        if cache.exists():
            saved=json.loads(cache.read_bytes())
            if saved['keys']!=keys or fingerprint(saved['heads'])!=saved['check']:
                raise ValueError('Damaged cached inference')
            heads=saved['heads']
        else:
            heads=measured(net,[row[-1] for row in batch],device)
            freeze(cache,dict(keys=keys,heads=heads,check=fingerprint(heads)))
        predictions.update(zip(keys,heads,strict=True))
        if i%200==0:
            print('scored',i,'seconds',round(time.monotonic()-begin,1),flush=True)
    result=[]
    for item,history,state,img in data:
        key=item['digest']
        raw=predictions.get(key)
        ranked=candidates(raw) if raw is not None else []
        best=ranked[0] if ranked else None
        result.append(dict(key=key,stamp=item['stamp'],group=item['group'],state=state,
            history=history,choice=best,options=raw))
    return result


def calibrate(rows, results, training):
    seen={r['digest']:r for r in rows if r['target']}
    values=[]
    for r in results:
        row=seen.pop(r['key'])
        if row['t']<0 and r['state']=='ready':
            values.append(r['choice']['score'] if r['choice'] else 0.)
    if seen or len(values)<(300 if training else 25):
        raise ValueError('Incomplete calibration')
    q=.998 if training else 1.
    return dict(n=len(values),q=q,score=float(np.quantile(values,q,method='higher')))


def calibrated(output):
    required = {}
    thresholds=[]
    for mode in ('train','valid'):
        path=output/(mode+'.json')
        scores=json.loads(path.read_bytes())['threshold']
        thresholds.append(scores['score'])
        required[mode]=digest(path)
    cutoff=max(.2,*thresholds)
    seal=dict(cutoff=cutoff,calibration=required)
    freeze(output/'limit.json',seal)
    return cutoff


def run(root, folder, output, mode, device, extra=None):
    cv2.setNumThreads(1)
    torch.set_num_threads(4)
    version,model=seal(output,device)
    freeze(output/'predict.json',version)
    fitting=mode in ('train','valid')
    limit=None if fitting else calibrated(output)
    if mode=='new':
        if extra is None:
            raise ValueError('Additional inputs required')
        rows=json.loads(extra.read_bytes())
        source=digest(extra)
        used={r['digest'] for n in PINS for r in manifest(folder,n)}
        if len({r['digest'] for r in rows}-used)!=len(rows):
            raise ValueError('Shared or duplicate images')
    else:
        rows=manifest(folder,mode)
        source=PINS[mode]
    if fitting:
        rows = [dict(r,target=r['target'] and r['t']<0) for r in rows]
    # No annotation, onset or relative time is supplied to the detector.
    public = [{k:r[k] for k in ('file','group','stamp','digest','size')} |
              dict(target=r.get('target',True)) for r in rows]
    outputs = infer(root,public,model,device,output/'cache'/mode)
    report = dict(weights=version['model'],inputs=source,configuration=fingerprint(version),
                  outputs=outputs,checksum=fingerprint(outputs))
    if fitting:
        report['threshold']=calibrate(rows,outputs,mode=='train')
        print('calibrated',report['threshold'],flush=True)
    else:
        report['limit']=limit
    freeze(output/(mode+'.json'),report)


if __name__=='__main__':
    os.umask(0o077)
    p=argparse.ArgumentParser(description=__doc__)
    for name in ('root','folder','output'):
        p.add_argument(name,type=Path)
    p.add_argument('mode',choices=(*PINS,'new'))
    p.add_argument('--device',choices=['cpu','mps','cuda'],default='cpu')
    p.add_argument('--extra',type=Path)
    run(**vars(p.parse_args()))

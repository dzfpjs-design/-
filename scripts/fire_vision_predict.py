"""Seal frame decisions before joining them to annotations or other detectors."""
import argparse
import json
import os
from pathlib import Path
import numpy as np
import torch

from scripts.fire_pair_train import digest,iou
from scripts.fire_pair_data import freeze
from scripts.fire_vision_cache import frames,PARTS,tensor
from scripts.fire_vision_train import Detector,config,score
from scripts.fire_history_views import fingerprint


def read(f):
    return json.loads(f.read_bytes())


def verify(work,device):
    out=work/'local'
    if read(out/'experiment.json')!=config(work,device):
        raise ValueError('Changed model protocol')
    selected=read(out/'selected.json')
    if selected!=max([r for r in read(out/'history.json') if 'utility' in r],key=lambda x:x['utility']):
        raise ValueError('Model selection changed')
    path=out/selected['file']
    if not path.resolve().is_relative_to(out.resolve()) or digest(path)!=selected['digest']:
        raise ValueError('Head integrity check')
    return path


def process(root,work,model,name):
    _,rows=frames(root,name)
    keys=[r['digest'] for r in rows]
    dest=work/'local'/(name+'.predictions.json')
    if not dest.exists():
        if model is None:
            raise FileNotFoundError('No recorded predictions')
        features=torch.from_numpy(tensor(work,name,rows))
        guesses=score(model,features,next(model.parameters()).device)
        outputs=[dict(key=r['digest'],group=r['group'],stamp=r['stamp'],items=p)
                 for r,p in zip(rows,guesses,strict=True)]
        freeze(dest,dict(outputs=outputs,checksum=fingerprint(outputs)))
    data=read(dest)
    if ([x['key'] for x in data['outputs']]!=keys or data['checksum']!=fingerprint(data['outputs'])
            or any(a['stamp']!=b['stamp'] or a['group']!=b['group']
                   for a,b in zip(rows,data['outputs'],strict=True))):
        raise ValueError('Missing or mismatched forecasts')
    return rows,data['outputs']


def calibrate(train,valid):
    def background(records):
        rows,peaks=records
        return [p['items'][0]['score'] for r,p in zip(rows,peaks,strict=True) if r['t']<0]
    a,b=background(train),background(valid)
    if len(a)!=647 or len(b)!=50:
        raise ValueError('Calibration population incomplete')
    limit=max(.20,float(np.quantile(a,.998,method='higher')),max(b))
    # Lower cutoff only when a strictly prior frame corroborates the same coordinates.
    paired=max(.20,float(np.quantile(a,.975,method='higher')),float(np.quantile(b,.95,method='higher')))
    return dict(single=limit,paired=paired)


def decide(rows,limits,temporal):
    previous={}
    choices=[]
    if not 0<=limits['paired']<=limits['single']<=1:
        raise ValueError('Unexpected decision threshold')
    ordered=sorted(rows,key=lambda r:(r['group'],r['stamp']))
    for r in ordered:
        now=r['items'][0]
        prior=previous.get(r['group'])
        if prior and prior['stamp']>=r['stamp']:
            raise ValueError('Duplicate time')
        match=None
        if temporal and prior and 48<=r['stamp']-prior['stamp']<=72:
            old=prior['items'][0]
            if (now['score']>limits['paired'] and old['score']>limits['paired']
                    and iou((old['box'],now['box']))>=.30):
                match=prior['key']
        alone=now['box'] if now['score']>limits['single'] else None
        choices.append(dict(key=r['key'],single=alone,paired=now['box'] if match else None,
                            previous=match))
        previous[r['group']]=r
    return choices


def run(root,work,device,verify_only):
    torch.set_num_threads(4)
    path=verify(work,device)
    out=work/'local'
    freeze(out/'protocol.json',dict(model=digest(path),source=digest(Path(__file__))))
    model=None
    if not verify_only:
        model=Detector()
        model.load_state_dict(torch.load(path,map_location='cpu',weights_only=True))
        model.eval().to(device)
    train,valid=[process(root,work,model,name) for name in PARTS[:2]]
    limits=calibrate(train,valid)
    freeze(out/'limits.json',limits)
    print('limits',limits,flush=True)
    for name in PARTS[2:]:
        _,raw=process(root,work,model,name)
        selected=decide(raw,limits,name=='timeline')
        doc=out/(name+'.decisions.json')
        record=dict(limits=limits,source=fingerprint(raw),rows=selected)
        if verify_only and (not doc.is_file() or read(doc)!=record):
            raise ValueError('Unverified model result')
        freeze(doc,record)
        print('processed',name,len(raw),flush=True)


if __name__=='__main__':
    os.umask(0o077)
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('root',type=Path)
    p.add_argument('work',type=Path)
    p.add_argument('--device',choices=['cpu','mps','cuda'],default='cpu')
    p.add_argument('--verify-only',action='store_true')
    run(**vars(p.parse_args()))

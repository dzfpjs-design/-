"""Choose only on development station-days, then lock before any cross-site results."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import argparse
import json
import os
import torch

from scripts import fire_dense_field as field, fire_dense_fit as fit, fire_feature_maps as maps
from scripts.fire_plume_inputs import partition
from scripts.fire_onset_rank import iou

CANDIDATES=(4,8,12,16,20,24)
PARTS=(*field.OLD,*field.SHIFT,*field.INCIDENT,'external')


def tag(path):
    return maps.digest(path.read_bytes())


def calibrate(root,device):
    out=root/field.DIRECTORY/field.RESULT
    training=out/'fit'
    plan=maps.seal(out/'selection.json',dict(
        candidates=CANDIDATES,development={k:field.identity(root,k) for k in field.DEV},
        rule='maximize early locations, then all locations and sum IoU, then earlier checkpoint',
        gate='maximum of labelled training-controls and unlabelled ridge monitoring budget + 0.0001',
        models={str(i):tag(training/f'{i:02}.json') for i in CANDIDATES},
        device=device,environment=str(torch.__version__),code=[tag(Path(x)) for x in (__file__,field.__file__,fit.__file__)]))
    if (out/'choice.json').is_file():
        rec=json.loads((out/'choice.json').read_bytes())
        if rec['plan']!=plan or rec['model']!=tag(training/f"{rec['epoch']:02}.pt"):
            raise ValueError('Changed calibration plan')
        return rec
    valid=field.development(root,'valid')
    ridge=field.development(root,'ridge')
    if len(valid)!=136 or len(ridge)!=356:
        raise ValueError('Unexpected calibration duration')
    values=[]
    for epoch in CANDIDATES:
        model=fit.load(training,epoch,device)
        found=dict(fit.infer(model,valid+ridge,device))
        control=max(found[x[0]]['score'] for x in valid if x[4] is None)+1.e-4
        # Count hints as operator load. Unknown backgrounds do not receive a negative training label.
        limit=max(control,max(found[x[0]]['score'] for x in ridge)+1.e-4)
        hits=early=located=0
        overlap=0.
        for key,_,_,seconds,box in valid:
            candidate=found[key]
            if not box or not candidate['box']:
                continue
            cross=iou(box,candidate['box'])
            located+=int(cross>=.5)
            if candidate['score']>=limit:
                hits+=int(cross>=.5)
                early+=int(cross>=.5 and 0<=seconds<=60)
                overlap+=cross
        item=dict(epoch=epoch,locations=hits,early=early,geometric=located,
                  sum_overlap=overlap,limit=limit,control=control,model=tag(training/f'{epoch:02}.pt'))
        values.append(item)
        print('epoch',epoch,hits,early,located,round(limit,3),flush=True)
    winner=max(values,key=lambda v:(v['early'],v['locations'],v['sum_overlap'],-v['epoch']))
    rec=dict(**winner,plan=plan,candidates=values)
    print('choice',winner['epoch'],maps.seal(out/'choice.json',rec),flush=True)
    return rec


def ordered(photos,source,index,recs):
    def compute(work):
        seq,keys=work
        local={x['digest']:index[x['digest']] if x['digest'] in keys else {'refs':[]} for x in seq}
        return list(field.sequence(seq,source,local,recs,keys))
    groups=partition(photos)
    jobs=[]
    for seq in groups:
        for begin in range(0,len(seq),24):
            chunk=seq[begin:begin+24]
            keys={s['digest'] for s in chunk}
            need=keys|{p for k in keys for p in index[k]['refs']}
            subset=[s for s in seq[:begin+len(chunk)] if s['digest'] in need]
            # Earlier context frames are needed as inputs, not evaluated as targets in this block.
            jobs.append((subset,keys))
    with ThreadPoolExecutor(max_workers=4) as pool:
        for i in range(0,len(jobs),8):
            for batch in pool.map(compute,jobs[i:i+8]):
                yield from batch


def replay(root,device,parts):
    out=root/field.DIRECTORY/field.RESULT
    chosen=calibrate(root,device)
    selection=tag(out/'choice.json')
    model=fit.load(out/'fit',chosen['epoch'],device)
    for part in parts:
        if part not in PARTS:
            raise ValueError('Wrong split')
        marker=out/(part+'.json')
        source,photos,index,recs=field.archive(root,part)
        signature=field.identity(root,part)
        if marker.exists():
            saved=json.loads(marker.read_bytes())
            if (saved['selection']!=selection or saved['source']!=signature
                    or maps.digest(json.dumps(saved['rows'],sort_keys=True).encode())!=saved['check']):
                raise ValueError('Different or damaged predictions')
        else:
            if part=='external':
                # Only author-checked triplets are eligible, including when other clocks are present.
                items=(row for seq in partition(photos) for row in field.sequence(seq,source,index,recs))
            else:
                items=ordered(photos,source,index,recs)
            predictions=dict(fit.infer(model,items,device))
            rows=[]
            for photo in photos:
                key=photo['digest']
                item=predictions.pop(key,None)
                if bool(index[key]['refs'])!=bool(item):
                    raise ValueError('Changed causal context')
                rows.append(dict(key=key,refs=index[key]['refs'],prediction=item))
            if predictions:
                raise ValueError('Extra frame predictions')
            check=maps.digest(json.dumps(rows,sort_keys=True).encode())
            maps.seal(marker,dict(rows=rows,source=signature,selection=selection,check=check))
        print(part,len(photos),tag(marker),flush=True)


if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('parts',nargs='+',choices=PARTS)
    parser.add_argument('--device',choices=['cpu','mps'],default='mps')
    args=parser.parse_args()
    torch.set_num_threads(3)
    replay(args.root,args.device,args.parts)

"""Predeclared replay-only checks for spurious changes. No model fitting here."""
import argparse
import json
from pathlib import Path
from itertools import combinations
import os

from scripts.fire_pair_data import freeze, sha
from scripts.fire_pair_eval import benchmark, normalize, overlap, read, seal, summarize


def agree(predictions,cutoff):
    """Use the most consistent subset of scale views, never count them as separate sightings."""
    valid=[]
    for pred in predictions:
        if not 0<=pred['score']<=1:
            raise ValueError('Invalid confidence')
        if pred['score']>=.2:
            valid.append((pred['score'],normalize(pred['box'])))
    for size in (3,2):
        compatible=[]
        for group in combinations(valid,size):
            score=sum(x[0] for x in group)/size
            if score<cutoff or min(overlap(a[1],b[1]) for a,b in combinations(group,2))<.30:
                continue
            box=[sum(x[1][i] for x in group)/size for i in range(4)]
            compatible.append((score,box))
        if compatible:
            return size,max(compatible)[1]
    return 0,None


def replay(rows,base,scales,cutoff):
    history={}
    triggered=[]
    seen=set()
    if len(scales)!=3:
        raise ValueError('Expected three image scales')
    for r,a,*predictions in zip(rows,base,*scales,strict=True):
        key=r['current']['digest']
        if key in seen or not all(p['key']==key for p in [a,*predictions]):
            raise ValueError('Out-of-order or repeated input')
        seen.add(key)
        stamp=r['current']['stamp']
        identity=(r['split'],r['site'],r['group'])
        previous=history.get(identity)
        if previous and stamp<=previous[0]:
            raise ValueError('Non-increasing capture time')
        votes,box=agree(predictions,cutoff)
        # Rechecking is causal: no later detection can be backdated.
        repeat=bool(box and previous and previous[1] and 1<=stamp-previous[0]<=90
                    and overlap(previous[1],box)>=.2)
        history[identity]=(stamp,box)
        dual=a['dual']
        chosen=predictions[0]['box'] if predictions[0]['score']>=cutoff else None
        triggered.append(dict(dual=dual,fixed=dual or chosen,
            scaled=dual or box,confirmed=dual or (box if repeat or votes==3 else None),
            repeated=dual or (box if repeat else None),supplement_only=box))
    return triggered


def extra_scales(root,rows,work,choice,device):
    import cv2
    import numpy as np
    import torch
    from scripts.fire_pair_model import PlumeNet,view,read_pair
    from scripts.fire_pair_train import predict
    torch.set_num_threads(4)
    cv2.setNumThreads(1)
    net=PlumeNet()
    net.load_state_dict(torch.load(work/choice['file'],map_location='cpu',weights_only=True))
    net.to(device)
    scales=[[],[]]
    for i in range(0,len(rows),12):
        current=rows[i:i+12]
        source=[]
        for row in current:
            if row['split']=='controls':
                source.append(np.concatenate([view(root,row[k]) for k in ('current','reference')],axis=2))
            else:
                source.append(read_pair(root,row))
        for out,(width,height,mirror) in zip(scales,[(768,480,False),(1536,960,True)],strict=True):
            inputs=[cv2.resize(x[:,::-1] if mirror else x,(width,height),
                               interpolation=cv2.INTER_LINEAR) for x in source]
            for r,v in zip(current,predict(net,inputs,device),strict=True):
                if mirror:
                    x,y,u,z=v['box']
                    v['box']=[1-u,y,1-x,z]
                out.append({**v,'key':r['current']['digest']})
    return scales


def preflight(folder,rows):
    known={(r['site'],r['group']) for r in read(folder/'test.json')}
    forbidden={r[k]['digest'] for name in ('train','valid','test','unseen_date')
               for r in read(folder/(name+'.json')) for k in ('current','reference')}
    if not rows:
        raise ValueError('Missing pre-onset pairs')
    for r in rows:
        if (r['split']!='preflight' or r['t']>=0 or r['box'] or (r['site'],r['group']) not in known
            or r['event']!=r['group'][:8]):
            raise ValueError('Incorrect control')
        for k in ('current','reference'):
            if (r[k]['digest'] in forbidden or Path(r[k]['file']).parent!=Path('frames')/r['group']
                    or '..' in Path(r[k]['file']).parts):
                raise ValueError('Input reused or unregistered')
    return rows


def run(root,folder,work,extras,mode,device):
    sets,choice=seal(root,folder,work,extras)
    # Lock the follow-up rules before processing additional background samples.
    freeze(work/'consistency.json',dict(source=sha(Path(__file__).read_bytes()),
                                        evaluation=sha((work/'evaluation.json').read_bytes())))
    if mode!='initial':
        rows=preflight(folder,read(folder/'preflight.json'))
        freeze(work/'preflight-lock.json',rows)
        if mode=='background-base':
            freeze(work/'preflight.reference.json',benchmark(root,rows,'coreml'))
            return
        if mode=='background':
            from scripts.fire_pair_eval import candidate
            freeze(work/'preflight.estimated.json',candidate(root,rows,device,work,choice))
        sets={'preflight':rows}
    for name,rows in sets.items():
        source=extras if name=='controls' else root
        file=work/(name+'.scales.json')
        if not file.exists():
            freeze(file,extra_scales(source,rows,work,choice,device))
        base=read(work/(name+'.reference.json'))
        outputs=replay(rows,base,[read(work/(name+'.estimated.json')),*read(file)],choice['cutoff'])
        results=summarize(rows,{k:[r[k] for r in outputs] for k in outputs[0]})
        freeze(work/(name+'.responses.json'),outputs)
        freeze(work/(name+'.consistency.json'),results)
        print(name,{k:[v['located'],v['early'],v['negative_frames']] for k,v in results['methods'].items()},flush=True)


if __name__=='__main__':
    os.umask(0o077)
    p=argparse.ArgumentParser(description=__doc__)
    for name in ('root','folder','work','extras'):
        p.add_argument(name,type=Path)
    p.add_argument('--mode',required=True,choices=('initial','background-base','background','verify-background'))
    p.add_argument('--device',default='cpu',choices=('cpu','mps','cuda'))
    run(**vars(p.parse_args()))

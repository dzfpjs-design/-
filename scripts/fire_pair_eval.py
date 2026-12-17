"""Lock and compare fixed-view camera results. Only consumes private replay files."""
import argparse
from collections import defaultdict
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import time
from PIL import Image

from scripts.fire_pair_data import SPLITS, date, freeze, plan, save, sha
from scripts.fire_bench import PRIMARY, SECONDARY, THRESHOLD
from scripts.fire_localization import normalize, overlap


def read(path):
    return json.loads(path.read_bytes())


def check_splits(parts):
    seen={}
    times=[]
    for key in SPLITS:
        if not parts[key]:
            raise ValueError('Empty split')
        for row in parts[key]:
            if row['split']!=key or row['event']!=row['group'][:8]:
                raise ValueError('Wrong assignment')
            for field,value in [('station',row['site']),('frame',row['current']['digest']),
                                ('frame',row['reference']['digest'])]:
                if key=='unseen_date' and field=='station':
                    continue
                if seen.setdefault((field,value),key)!=key:
                    raise ValueError('Leakage across splits')
            start=row['current']['stamp']-row['t']
            times.append((key,date(row['group']),start))
    times=set(times)
    if any(i!=j and (abs(day-when)<2 or abs(start-at)<36*3600)
           for i,day,start in times for j,when,at in times):
        raise ValueError('Insufficient time separation')


def controls(root):
    from scripts.fire_new_controls import verify
    rows=read(root/'manifest.json')
    verify(root,rows)
    groups=defaultdict(list)
    for r in rows:
        with Image.open(root/r['file']) as im:
            item=dict(file=r['file'],size=list(im.size),digest=r['sha256'],stamp=r['time'])
        groups[r['group']].append((r,item))
    output=[]
    for group,frames in sorted(groups.items()):
        frames.sort(key=lambda k:k[1]['stamp'])
        for i,(r,current) in enumerate(frames[1:],1):
            ref=min(frames[:i],key=lambda f:abs(current['stamp']-f[1]['stamp']-300))[1]
            seconds=current['stamp']-ref['stamp']
            if seconds<=0 or current['size']!=ref['size'] or current['digest']==ref['digest']:
                raise ValueError('Incompatible negative pair')
            # Keep actual video seconds, including time lapse. These are a
            # separate short-interval stress test, not monitoring hours.
            output.append(dict(event=group,group=group,site=r['site'],split='controls',
                               t=r['time'],current=current,reference=ref,dt=seconds,
                               box=None,time_lapse=r['time_lapse'],scene=r['scene']))
    return output


def seal(root,folder,work,extras):
    inputs=read(work/'protocol.json')
    choice=read(work/'selected.json')
    if (choice['protocol']!=sha((work/'protocol.json').read_bytes())
            or choice['file']!=f"weights-{int(choice['epoch'])}.pt"
            or choice['sha256']!=sha((work/choice['file']).read_bytes())):
        raise ValueError('Changed training checkpoint')
    for name,digest in inputs['sources'].items():
        if sha(Path(__file__).with_name(name).read_bytes())!=digest:
            raise ValueError('Training code changed')
    for k,digest in inputs['inputs'].items():
        if sha((folder/(k+'.json')).read_bytes())!=digest:
            raise ValueError('Development input changed')
    if plan(root,False)!=read(folder/'plan.json'):
        raise ValueError('Catalogue changed')
    parts={k:read(folder/(k+'.json')) for k in SPLITS}
    check_splits(parts)
    for row in read(folder/'plan.json')['samples']:
        if not any(s['group']==row['group'] and s['t']==row['t'] and
                   s['site']==row['site'] and
                   all(s[k]['file']=='frames/'+row['group']+'/'+row[k]['name']
                       and s[k]['stamp']==row[k]['stamp'] for k in ('reference','current')) and
                   (None if not row['box'] else list(normalize(row['box'],*s['current']['size'])))==s['box']
                   for s in parts[row['split']]):
            raise ValueError('Changed pair')
    if sum(map(len,parts.values()))!=len(read(folder/'plan.json')['samples']):
        raise ValueError('Sample count changed')
    evaluation={k:parts[k] for k in ['test','unseen_date']}
    if extras:
        evaluation['controls']=controls(extras)
        used={r[k]['digest'] for split in parts.values() for r in split for k in ('reference','current')}
        if any(r[k]['digest'] in used for r in evaluation['controls'] for k in ('reference','current')):
            raise ValueError('Control leakage')
    freeze(work/'evaluation.json',dict(choice=choice,samples=evaluation,
        script=sha(Path(__file__).read_bytes()),primary=PRIMARY,secondary=SECONDARY,threshold=THRESHOLD))
    return evaluation,choice


def benchmark(root,rows,backend):
    from generic_agents.fire_compute import load_detector
    detector=load_detector(backend)
    if (detector.primary.digest,detector.secondary.digest)!=(PRIMARY,SECONDARY):
        raise ValueError('Changed baseline')
    output=[]
    for row in rows:
        path=root/row['current']['file']
        raw=path.read_bytes()
        if sha(raw)!=row['current']['digest']:
            raise ValueError('Changed baseline frame')
        # Epoch only supplies increasing playback timestamps for the
        # controls, never a real date of acquisition.
        at=row['current']['stamp']+(946684800 if row['split']=='controls' else 0)
        pred=detector.analyze(raw,captured_at=datetime.fromtimestamp(at,timezone.utc),
            scope_id='offline',source_id=row['site'],view_id=row['group'],threshold=THRESHOLD)
        if pred['secondary_score'] is None:
            raise ValueError('Incomplete reference')
        output.append(dict(key=row['current']['digest'],score=pred['smoke_probability'],
            primary=pred['box'] if pred['alarm'] else None,
            dual=pred['follow_up_box'] if pred['follow_up'] else None))
    return output


def candidate(root,rows,device,work,choice):
    import cv2
    import torch
    import numpy as np
    from scripts.fire_pair_model import PlumeNet, view, read_pair
    from scripts.fire_pair_train import predict
    cv2.setNumThreads(1)
    torch.set_num_threads(4)
    net=PlumeNet()
    net.load_state_dict(torch.load(work/choice['file'],map_location='cpu',weights_only=True))
    net.to(device)
    frames=[]
    for row in rows:
        if row['split']=='controls':
            frames.append(np.concatenate([view(root,row[k]) for k in ('current','reference')],axis=2))
        else:
            frames.append(read_pair(root,row))
    start=time.monotonic()
    out=list(predict(net,frames,device))
    print('model seconds including first batch',round(time.monotonic()-start,3),flush=True)
    for r,pred in zip(rows,out,strict=True):
        pred['key']=r['current']['digest']
    return out


def summarize(rows,results):
    # Count a date once. For multi-camera fires the first archived onset
    # sets the common deadline. A later camera never resets the clock.
    def ids(seq):
        return {r['event'] for r in seq}
    starts={d:min(r['current']['stamp']-r['t'] for r in rows if r['event']==d) for d in ids(rows)}
    def early(r):
        return 0<=r['current']['stamp']-starts[r['event']]<=60
    pos=[r for r in rows if r['box']]
    neg=[r for r in rows if r['t']<0 or r['split']=='controls']
    summary=dict(labelled=len(ids(pos)),frames=len(pos),early=len(ids(filter(early,pos))),
                 negatives=len(neg),negative_groups=len(ids(neg)),methods={})
    for method,estimates in results.items():
        firing=[]
        hits=[]
        false=[]
        for r,box in zip(rows,estimates,strict=True):
            if box is None:
                continue
            if not normalize(box):
                raise ValueError('Expected rectangle')
            if r['box']:
                firing.append(r)
                if overlap(box,r['box'])>=.5:
                    hits.append(r)
            elif r['t']<0 or r['split']=='controls':
                false.append(r)
        summary['methods'][method]=dict(located=len(ids(hits)),frames=len(hits),
            early=len(ids(filter(early,hits))),response=len(ids(firing)),
            negative_groups=len(ids(false)),negative_frames=len(false))
    return summary


def compare(rows,ref,test,cutoff):
    methods=defaultdict(list)
    for r,a,b in zip(rows,ref,test,strict=True):
        if not r['current']['digest']==a['key']==b['key']:
            raise ValueError('Misaligned trial')
        if not 0<=b['score']<=1 or not .2<=cutoff<=1:
            raise ValueError('Invalid cutoff or score')
        methods['primary'].append(a['primary'])
        methods['dual'].append(a['dual'])
        chosen=b['box'] if b['score']>=cutoff else None
        methods['candidate'].append(chosen)
        methods['supplement'].append(a['dual'] or chosen)
        methods['no_cutoff'].append(b['box'])
    return summarize(rows,methods)


def run(root,folder,work,extras,mode,device,backend):
    sets,choice=seal(root,folder,work,extras)
    for name,rows in sets.items():
        source=extras if name=='controls' else root
        ref=work/(name+'.reference.json')
        pred=work/(name+'.estimated.json')
        if mode=='baseline':
            freeze(ref,benchmark(source,rows,backend))
        elif mode=='candidate':
            freeze(pred,candidate(source,rows,device,work,choice))
        else:
            results=compare(rows,read(ref),read(pred),choice['cutoff'])
            freeze(work/(name+'.metrics.json'),results)
            print(name,results,flush=True)


if __name__=='__main__':
    os.umask(0o077)
    p=argparse.ArgumentParser(description=__doc__)
    for name in ('root','folder','work'):
        p.add_argument(name,type=Path)
    p.add_argument('--extras',type=Path)
    p.add_argument('--mode',choices=('baseline','candidate','report'),required=True)
    p.add_argument('--device',default='cpu',choices=('cpu','mps','cuda'))
    p.add_argument('--backend',default='cpu',choices=('cpu','coreml'))
    run(**vars(p.parse_args()))

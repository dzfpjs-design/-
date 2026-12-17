"""Score only new motion proposals with a second temporal check. Archive research only."""
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
import argparse

import numpy as np
import torch

from scripts import fire_lens_series as series, fire_lens_calibrate as cal
from scripts.fire_lens_features import regions,tiles
from scripts.fire_onset import read,lock,require,fingerprint,serialize
from scripts.fire_onset_rank import iou
from scripts.fire_plume_inputs import file_sha

MODEL='80e5858c24f1cf4f031fd9ae681edcb72fb07c55afe4a0f5e03726164e856161'
FEATURES=cal.fit.src
METHODS=('verified','overlap')


def gate(proposal, prediction, cutoff, required):
    """Use the second-stage score only as a veto, never move or create an alert."""
    if not proposal or prediction is None:
        return None
    b=prediction['after']
    if not np.isfinite([*b,prediction['score']]).all() or not (0<=b[0]<b[2]<=1 and 0<=b[1]<b[3]<=1):
        raise ValueError('Check the second-stage prediction')
    if prediction['score']<cutoff or iou(proposal,b)<required:
        return None
    return proposal


def prepare(job):
    from generic_agents.smoke_detector import _decode
    src,seq,i,meta,dest,plan=job
    key=meta['key']
    target=dest/(key+'.npz')
    receipt=target.with_suffix('.json')
    if receipt.exists():
        check=read(receipt)
        require(check['plan']==plan and check['key']==key and file_sha(target)==check['sha'],'Checkpoint changed')
        return check
    history=series.scan.data
    indices=history.history(seq,i)
    require([seq[j]['digest'] for j in indices]==meta['refs'] and len(indices)==3,'Different references')
    frame=history.foreground(history.decode(src,seq[i]),[history.decode(src,seq[j]) for j in indices])
    require(frame is not None,'Lost registration')
    blob=(src/seq[i]['file']).read_bytes()
    require(fingerprint(blob)==key,'Image changed')
    original=_decode(blob)
    change=np.sort(frame[:,:,3:6],axis=2)[:,:,1]
    enhanced=series.detect.enhance(original,change)
    pair=series.detect.pair
    values=dict(primary=series.detect.infer(original,pair.primary,1280,True),
                secondary=series.detect.infer(original,pair.secondary,1024,True),
                enhanced=series.detect.infer(enhanced,pair.primary,1280,True))
    peak=values['enhanced']
    require(np.array_equal(peak[peak[:,4].argmax()],meta['coarse']),'First-stage model differs')
    boxes,attr=regions(values)
    cache=target.with_suffix('.partial')
    with cache.open('wb') as f:
        np.savez(f,boxes=boxes,attrs=attr,crops=tiles(frame,boxes))
    cache.replace(target)
    result=dict(plan=plan,key=key,sha=file_sha(target))
    lock(receipt,result)
    return result


def init():
    torch.set_num_threads(1)
    series.init()


def batch(root,dest,part,folder):
    src,frames=series.scan.frames(root,part,series.UNSEEN)
    plan=series.specification(frames)
    srcdir=dest/'series'/part
    require(read(srcdir/'plan.json')==plan,'Different input or algorithm')
    current=series.scan.read_packet(srcdir/'observed.json',fingerprint(serialize(plan)))
    require([r['key'] for r in current]==[f['digest'] for f in frames],'Changed sequence')
    lookup={r['key']:r for r in current}
    jobs=[]
    for seq in series.partition(frames):
        for i,frame in enumerate(seq):
            item=lookup[frame['digest']]
            if not series.policy(item)['paired']:
                continue
            indices=series.scan.data.history(seq,i)
            context=[seq[j] for j in indices]+[frame]
            context.sort(key=lambda x:x['stamp'])
            require(all((src/f['file']).resolve().is_relative_to(src.resolve())
                        and file_sha(src/f['file'])==f['digest'] for f in context),'Image changed')
            jobs.append((src,context,len(context)-1,item,folder))
    return jobs


def stage(root,dest,workers):
    path=dest/'check'
    path.mkdir(mode=0o700,exist_ok=True)
    model=read(dest/'calibrated/model.json',MODEL)
    recipe=read(dest/'calibrated/plan.json',model['plan'])
    require(recipe==cal.plan(recipe['device']),'Calibration changed')
    jobs=[]
    for part in series.PARTS:
        jobs.extend(batch(root,dest,part,path))
    keys=[job[3]['key'] for job in jobs]
    require(len(set(keys))==len(keys),'Repeated candidate')
    plan=dict(code=file_sha(Path(__file__)),model=MODEL,keys=fingerprint(serialize(keys)),
              series=[file_sha(dest/'series'/k/'observed.json') for k in series.PARTS])
    lock(path/'plan.json',plan)
    pin=fingerprint(serialize(plan))
    records=[]
    with ProcessPoolExecutor(workers,initializer=init) as pool:
        for item in pool.map(prepare,[(*job,pin) for job in jobs]):
            records.append(item)
            if len(records)%40==0:
                print('cropped',len(records),len(jobs),flush=True)
    lock(path/'records.json',records)
    scores=[]
    for begin in range(0,len(records),60):
        arrays=[]
        subset=records[begin:begin+60]
        for record in subset:
            cache=path/(record['key']+'.npz')
            require(file_sha(cache)==record['sha'],'Changed cached proposal')
            with np.load(cache,allow_pickle=False) as data:
                arrays.append((data['boxes'],data['attrs'],data['crops']))
        b,a,x=[np.stack(v) for v in zip(*arrays,strict=True)]
        result=cal.ensemble(dest/'calibrated',model['files'],cal.fit.stack((x,a),'cpu'))
        scores.extend(cal.fit.propose(b,result.reshape(len(b),b.shape[1],5),[x['key'] for x in subset]))
        print('verified',len(scores),flush=True)
    series.scan.seal(path/'predictions.json',pin,scores)
    print(file_sha(path/'predictions.json'))


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('root',type=Path)
    p.add_argument('dest',type=Path)
    p.add_argument('--workers',type=int,default=8)
    args=p.parse_args()
    torch.set_num_threads(4)
    stage(args.root.resolve(),args.dest,args.workers)

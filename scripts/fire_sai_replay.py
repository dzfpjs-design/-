"""Fixed external still-image replay, no labels, training, API, network or dispatch."""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
import json
import multiprocessing
import time

from scripts.fire_sai_source import INDEX, REV, encode, load, require, sha, store, verify
from scripts.fire_bench import Candidate, PRIMARY, SECONDARY, CANDIDATE
from generic_agents.fire_compute import load_detector
from generic_agents.fire_visibility import inspect_frames
from generic_agents.smoke_detector import _decode


def protocol():
    import cv2
    import numpy
    import onnxruntime
    root=Path(__file__).resolve().parents[1]
    paths=[root/'scripts'/(name+'.py') for name in (
        'fire_bench','fire_sai_source','fire_sai_replay','fire_sai_score')]
    paths.extend(root/'src/generic_agents'/(name+'.py') for name in
        ('smoke_detector','smoke_fixed_view','smoke_sequence','smoke_triage','fire_compute','fire_visibility'))
    return dict(revision=REV,files=INDEX,models=[PRIMARY,SECONDARY,CANDIDATE],
                unit='single_image',n=1092,threshold=.5,top_boxes=1,iou=[.1,.5],
                excludes='exact sha256 overlaps with the entire upstream train split',
                source={p.name:sha(p.read_bytes()) for p in paths},
                runtime=[cv2.__version__,numpy.__version__,onnxruntime.__version__])


def _setup(candidate):
    global pair,challenger
    pair=load_detector('cpu')
    require([pair.primary.digest,pair.secondary.digest]==[PRIMARY,SECONDARY],'Unexpected detector')
    challenger=Candidate(candidate)


def photo(root,x):
    raw=(root/'images'/(x['sha']+'.jpg')).read_bytes()
    require(verify(raw,x['n'],x['sha']),'Image digest mismatch')
    return raw


def _run(job):
    root,x,pin=job
    data=photo(root,x)
    # No two still images are ever assumed to be adjacent, even within one camera.
    stamp=datetime(2000,1,1,tzinfo=timezone.utc)
    pair._history.clear()
    start=time.perf_counter_ns()
    sample=pair.analyze(data,captured_at=stamp,scope_id='archive',source_id=x['sha'],
                        view_id=x['sha'],threshold=.5)
    inspect_frames([sample],[(stamp,data)])
    require(sample['secondary_score'] is not None,'Degraded primary policy')
    split=time.perf_counter_ns()
    img=_decode(data)
    score,box=challenger(img)
    end=time.perf_counter_ns()
    record=dict(sha=x['sha'],pixels=sha(encode(img.shape)+img.tobytes()),
                primary=sample['smoke_probability'],primary_box=sample['box'],
                secondary=sample['secondary_score'],secondary_box=sample['secondary_box'],
                candidate=score,candidate_box=box,alarm=sample['alarm'],base=sample['follow_up_box'],
                visibility=sample['visibility'],us=[(split-start)//1000,(end-split)//1000])
    body=encode(dict(pin=pin,result=record))
    store(root/'parts'/(x['sha']+'.json'),encode(dict(digest=sha(body),payload=json.loads(body))))
    return x['sha']


def part(root,x,pin):
    packet=json.loads((root/'parts'/(x['sha']+'.json')).read_bytes())
    body=packet['payload']
    require(sha(encode(body))==packet['digest'] and body['pin']==pin and body['result']['sha']==x['sha'],
            'Checkpoint mismatch')
    return body['result']


def replay(root,candidate,workers,timeout):
    batch=load(root)
    config=encode(protocol())
    pin=sha(config)
    store(root/'protocol.json',config)
    print('protocol',pin,flush=True)
    deadline=time.monotonic()+timeout
    remaining=[]
    for x in batch:
        if (root/'parts'/(x['sha']+'.json')).exists():
            part(root,x,pin)
        else:
            remaining.append(x)
    ctx=multiprocessing.get_context('spawn')
    with ProcessPoolExecutor(workers,mp_context=ctx,initializer=_setup,initargs=(candidate,)) as pool:
        while remaining:
            available=[x for x in remaining if (root/'images'/(x['sha']+'.jpg')).is_file()]
            if not available:
                require(time.monotonic()<deadline,'Waiting for photos. Resume when all files are available.')
                time.sleep(3)
                continue
            for key in pool.map(_run,((root,x,pin) for x in available)):
                remaining=[x for x in remaining if x['sha']!=key]
                if len(remaining)%10==0:
                    store(root/'infer-status.json',encode(dict(remaining=len(remaining),pin=pin)),mutable=True)
    require(config==encode(protocol()),'Settings changed')
    for x in batch:
        photo(root,x)
    rows=[part(root,x,pin) for x in batch]
    body=encode(dict(protocol=pin,rows=rows))
    store(root/'predictions.json',body)
    print('sealed',len(rows),sha(body),flush=True)


if __name__=='__main__':
    cli=argparse.ArgumentParser()
    cli.add_argument('root',type=Path)
    cli.add_argument('candidate',type=Path)
    cli.add_argument('--workers',type=int,choices=range(1,9),default=2)
    cli.add_argument('--wait',type=int,default=0)
    args=cli.parse_args()
    replay(args.root,args.candidate,args.workers,args.wait)

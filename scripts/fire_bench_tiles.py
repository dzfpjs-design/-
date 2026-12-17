"""Predeclared image scale comparison on *separate* development and holdout groups."""
from __future__ import annotations

import argparse
import io
import json
import multiprocessing
import os
import time
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from scripts import fire_bench as bench
from scripts.fire_bench_report import analyze, _summary


def _compressed(image):
    from PIL import Image
    raw = Image.fromarray(image[:, :, ::-1])
    raw.thumbnail((1280, 720))
    stream = io.BytesIO()
    raw.save(stream, format='JPEG', quality=72, optimize=False)
    return bench._decode(stream.getvalue())


def _stretch(image):
    """Model-card square RGB/PIL pipeline, including the score from the highest box."""
    from PIL import Image
    import numpy as np
    candidate = bench._candidate
    array = np.asarray(Image.fromarray(image[:, :, ::-1]).resize((1024,1024)))
    x = np.ascontiguousarray(array.transpose(2,0,1)[None],dtype=np.float32)/255.
    y = candidate.model.run(None,{candidate.name:x})[0]
    if y.shape[:2] != (1,5) or not np.isfinite(y[0,4]).all():
        raise ValueError('Invalid candidate output')
    return float(y[0,4].max())


def _one(root, samples):
    from generic_agents.smoke_fixed_view import camera_view, comparable_views, detail_lead
    from generic_agents.smoke_sequence import SmokeFrame
    det = bench._detector
    det._history.clear()
    history = defaultdict(list)
    results = []
    for s in samples:
        raw = bench._read(root,s)
        stamp = datetime.fromtimestamp(s['timestamp'],timezone.utc)
        start = time.perf_counter()
        pred = det.analyze(raw, captured_at=stamp, scope_id=s['fire_id'],
                           source_id=s['site'],view_id=s['view'])
        if pred['secondary_score'] is None:
            raise ValueError('Missing auxiliary score')
        img = bench._decode(raw)
        frame = SmokeFrame(s['fire_id'], s['site'], s['view'], s['sha256'], stamp,
                           pred['smoke_probability'],pred['box'],pred['secondary_score'],pred['secondary_box'])
        t = time.perf_counter()
        view = camera_view(frame,img,detector=det.primary)
        prior = history[(s['group'],s['view'])]
        aligned = len(comparable_views(view,prior))
        lead = detail_lead(view,prior)
        prior.append(view)
        ms = round((time.perf_counter()-t)*1000,2)
        raw_primary = pred['smoke_probability']
        primary_720p = det.primary(_compressed(img))[0]
        crop_score = max([0.] + [float(score) for score,_ in view.details])
        results.append(dict(sha256=s['sha256'],cost_ms=ms,
            comparables=aligned, crop_score=crop_score, lead=bool(lead),
            prediction=dict(primary=raw_primary, primary_720p=primary_720p,
                yolo11s_letterboxed=bench._candidate(img)[0], yolo11s_card=_stretch(img),
                baseline_review=pred['follow_up'],
                tiled_review=bool(pred['follow_up'] or lead),
                single_crop=bool(pred['follow_up'] or crop_score >= .5),
                high_or_persistent=bool(pred['follow_up'] or crop_score >= .8 or lead))))
        results[-1]['compare_wall_ms']=round((time.perf_counter()-start)*1000,2)
    return results


def _event(root, samples, folder, pin):
    key=bench.checksum(bench.encode((pin,samples)))
    path=folder/(key+'.json')
    if path.exists():
        obj=json.loads(path.read_bytes())
        if (obj['key'] != key or len(obj['rows']) != len(samples)
                or obj['integrity'] != bench.checksum(bench.encode(obj['rows']))):
            raise ValueError('Inconsistent tile results')
        for sample in samples:
            bench._read(root,sample)
        return obj['rows']
    rows=_one(root,samples)
    bench.save(path,dict(key=key,rows=rows,integrity=bench.checksum(bench.encode(rows))))
    return rows


def independent(samples, prior_sets, isolate_stations):
    for earlier in prior_sets:
        for k in ('sha256','group','fire_id')+(('site',) if isolate_stations else ()):
            if {s[k] for s in earlier} & {s[k] for s in samples}:
                raise ValueError('Repeated '+k)


def run(manifest,runtime,candidate,target,*,jobs,prior,isolate,expected):
    target.mkdir(parents=True,exist_ok=True)
    root = manifest.resolve().parent
    data = manifest.read_bytes()
    samples = json.loads(data)
    if not samples or len({s['split'] for s in samples}) != 1:
        raise ValueError('Each replay must have a single, explicit split')
    if samples[0]['split'] not in ('development','holdout','blind'):
        raise ValueError('Bad split')
    checked=bench.check_manifest([dict(s,split='blind') for s in samples])
    if len(checked)!=expected:
        raise ValueError('Incomplete data')
    independent(samples,[json.loads(p.read_bytes()) for p in prior],False)
    independent(samples,[json.loads(p.read_bytes()) for p in isolate],True)
    protocol = {**bench._pin(), 'tiling':bench.checksum(Path(__file__).read_bytes()),
                'manifest':bench.checksum(data),'parallelism':jobs,
                'against':[bench.checksum(p.read_bytes()) for p in prior],
                'isolate_stations':[bench.checksum(p.read_bytes()) for p in isolate]}
    saved = target/'protocol.json'
    if saved.is_file() and json.loads(saved.read_bytes())!=protocol:
        raise ValueError('Protocol changed')
    bench.save(saved,protocol)
    env=json.loads(runtime.read_bytes())
    pins = {k:env[k] for k in ('GA_SMOKE_PRIMARY_ONNX','GA_SMOKE_SECONDARY_ONNX')}
    out=[]
    folder = target/'events'
    folder.mkdir(exist_ok=True)
    with ProcessPoolExecutor(jobs,mp_context=multiprocessing.get_context('spawn'),
                             initializer=bench._init,initargs=(pins,candidate)) as pool:
        tasks = {k:pool.submit(_event,root,items,folder,protocol) for k,items in checked.items()}
        for i,(k,task) in enumerate(tasks.items()):
            batch=task.result()
            for sample,result in zip(checked[k],batch,strict=True):
                if sample['sha256']!=result['sha256']:
                    raise ValueError('Wrong replay frame')
                out.append({**sample,**result, 'split':samples[0]['split']})
            bench.save(target/'status.json',dict(complete=i+1,total=expected,frames=len(out)))
    summary = dict(results=analyze(out,list(out[0]['prediction'])), samples=len(out),
                   matched_views=sum(bool(r['comparables']) for r in out),
                   crop_ms=_summary([r['cost_ms'] for r in out]))
    bench.save(target/'report.json',summary)
    return len(out)


if __name__=='__main__':
    cli=argparse.ArgumentParser(description=__doc__)
    for k in ('manifest','runtime','candidate','target'):
        cli.add_argument(k,type=Path)
    cli.add_argument('--jobs',type=int,default=1,choices=range(1,9))
    cli.add_argument('--prior',type=Path,action='append',default=[])
    cli.add_argument('--isolate',type=Path,action='append',default=[])
    cli.add_argument('--expected',type=int,required=True)
    os.umask(0o077)
    print('Frames',run(**vars(cli.parse_args())))

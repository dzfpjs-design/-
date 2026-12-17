"""Isolated comparison of five-frame inference versus same-read temporal support."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path

from scripts.fire_alert_video import MANIFEST, checked, save


def sample_times(timestamps, scale):
    if (not timestamps or Fraction(scale)<=0 or any(type(t) is not int for t in timestamps)
            or any(a>=b for a,b in zip(timestamps,timestamps[1:]))):
        raise ValueError('Invalid frame clock')
    clock = Fraction(scale)
    prior = None
    for n,t in enumerate(timestamps):
        if prior is None or (t-prior)*clock>=Fraction(1,4):
            prior=t
            yield n, float((t-timestamps[0])*clock)


def init():
    import cv2
    from scripts import fire_lens_detect
    global pair
    cv2.setNumThreads(1)
    fire_lens_detect.init()
    pair=fire_lens_detect.pair


def evaluate(part,context):
    from generic_agents.fire_inference_worker import _score
    window=context['_segment']
    window['batch']+=1
    rows=_score(pair,[(stamp,data) for _,_,stamp,data in part],context)
    window['history']=json.loads(json.dumps(rows[-1].pop('_next_window'),allow_nan=False))
    output=[]
    for row,(index,at,stamp,data) in zip(rows,part,strict=True):
        if row.get('comparison_failed') or (row['smoke_probability']>=context['threshold'])!=row['alarm']:
            raise ValueError('Comparison or native alarm changed')
        output.append(dict(frame=index,at=at,sha=sha256(data).hexdigest(),
                           alarm=row['alarm'],score=row['smoke_probability'],secondary=row['secondary_score'],
                           follow=row['follow_up'],review=row.get('temporal_review'),
                           box=row['box'],secondary_box=row['secondary_box'],visibility=row['visibility']))
    return output


def stats(rows):
    return dict(frames=len(rows),alarms=sum(r['alarm'] for r in rows),follow=sum(r['follow'] for r in rows),
                matched=sum(bool(r['review']) for r in rows),
                first=next((r['at'] for r in rows if r['review']),None))


def process(root,dest,entry,plan):
    import cv2
    from PIL import Image
    key=entry['sha256']
    source=(root/entry['file']).resolve()
    pts=(root/entry['pts_file']).resolve()
    if not source.is_relative_to(root) or not pts.is_relative_to(root):
        raise ValueError('Bad archive path')
    checked(source,key)
    ticks=json.loads(checked(pts,entry['pts_sha256']))
    wanted=dict(sample_times(ticks,entry['time_base']))
    target=dest/(key+'.json')
    seal=target.with_suffix('.sha')
    if seal.exists():
        saved=json.loads(checked(target,seal.read_text()))
        if saved['key']!=key or saved['plan']!=plan or [
                (r['frame'],r['at']) for r in saved['rows']]!=list(wanted.items()):
            raise ValueError('Incompatible checkpoint')
        return stats(saved['rows'])
    context=dict(scope_id=plan,source_id=key,view_id=key,threshold=.5)
    reader=cv2.VideoCapture(str(source))
    epoch=datetime(2020,1,1,tzinfo=timezone.utc)
    part,rows,segment=[],[],None
    try:
        for n in range(len(ticks)):
            ok,bgr=reader.read()
            if not ok or bgr.shape[:2]!=(entry['height'],entry['width']):
                raise ValueError('Decode failure')
            if n not in wanted:
                continue
            at=wanted[n]
            if int(at//60)!=segment:
                if part:
                    rows.extend(evaluate(part,context))
                    part=[]
                segment=int(at//60)
                context['_segment']=dict(segment=f'{key}-{segment}',batch=0)
            picture=Image.fromarray(cv2.cvtColor(bgr,cv2.COLOR_BGR2RGB))
            picture.thumbnail((1280,720))
            stream=BytesIO()
            picture.save(stream,format='JPEG',quality=72,optimize=False)
            part.append((n,at,epoch+timedelta(seconds=at),stream.getvalue()))
            if len(part)==5:
                rows.extend(evaluate(part,context))
                part=[]
        if reader.read()[0] or len(ticks)!=entry['decoded_frames']:
            raise ValueError('Unexpected frame count')
        if part:
            rows.extend(evaluate(part,context))
    finally:
        reader.release()
    fingerprint=save(target,dict(plan=plan,key=key,rows=rows))
    seal.write_text(fingerprint)
    return stats(rows)


def run(source,dest,workers):
    import cv2,onnxruntime
    from generic_agents import (smoke_detector, smoke_fixed_view, fire_temporal, fire_inference_worker,
                                smoke_triage, smoke_sequence, fire_visibility)
    from scripts import fire_bench
    data=json.loads(checked(source/'manifest.json',MANIFEST))
    dest.mkdir(mode=0o700,parents=True,exist_ok=True)
    plan=save(dest/'plan.json',dict(source=MANIFEST,models=[fire_bench.PRIMARY,fire_bench.SECONDARY],
        threshold=.5,cadence=.25,seconds=60,cv2=cv2.__version__,onnx=onnxruntime.__version__,
        code=[sha256(Path(p).read_bytes()).hexdigest() for p in
              (__file__,smoke_detector.__file__,smoke_fixed_view.__file__,fire_temporal.__file__,
               fire_inference_worker.__file__,smoke_triage.__file__,smoke_sequence.__file__,
               fire_visibility.__file__)]))
    entries=sorted(data,key=lambda d:('pos05' not in d['file'],'pos07' not in d['file'],d['category'],d['file']))
    with ProcessPoolExecutor(workers,initializer=init) as pool:
        jobs={d['file']:pool.submit(process,source,dest,d,plan) for d in entries}
        output={}
        for name,future in jobs.items():
            output[name]=future.result()
            print(name,output[name],flush=True)
    print(save(dest/'summary.json',output))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source',type=Path)
    parser.add_argument('dest',type=Path)
    parser.add_argument('--workers',type=int,default=3)
    args=parser.parse_args()
    run(args.source.resolve(),args.dest.resolve(),args.workers)

"""Replay the FIRESENSE PTS at the five-frame camera cadence. Offline, no service calls."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path

MANIFEST='ec2d72c0e4018efd138420d6070bb8ce71331129fc4c791fe8a3177985ac2829'


def checked(path, sha):
    raw=path.read_bytes()
    if sha256(raw).hexdigest()!=sha:
        raise ValueError('Changed archive object')
    return raw


def cadence(clock, time_base):
    """First decoded exposure at least half a second after the previous retained exposure."""
    scale=Fraction(time_base)
    if not clock or scale<=0 or any(type(x) is not int for x in clock) or any(
            b<=a for a,b in zip(clock,clock[1:])):
        raise ValueError('Invalid source times')
    keep={}
    previous=None
    for n,ts in enumerate(clock):
        if previous is None or (ts-previous)*scale>=Fraction(1,2):
            keep[n]=float((ts-clock[0])*scale)
            previous=ts
    return keep


def start():
    import cv2
    from scripts import fire_lens_detect
    global detector
    cv2.setNumThreads(1)
    fire_lens_detect.init()
    detector=fire_lens_detect.pair


def save(path, value):
    data=json.dumps(value,allow_nan=False,sort_keys=True,separators=(',',':')).encode()
    if path.exists():
        if path.read_bytes()!=data:
            raise ValueError('Sealed result changed')
    else:
        tmp=path.with_suffix('.tmp')
        tmp.write_bytes(data)
        tmp.replace(path)
    return sha256(data).hexdigest()


def replay(job):
    import cv2
    from PIL import Image
    src,dest,row,pin=job
    video=(src/row['file']).resolve()
    stamps=(src/row['pts_file']).resolve()
    if not video.is_relative_to(src) or not stamps.is_relative_to(src):
        raise ValueError('Invalid source path')
    checked(video,row['sha256'])
    clock=json.loads(checked(stamps,row['pts_sha256']))
    keep=cadence(clock,row['time_base'])
    target=dest/(row['sha256']+'.json')
    receipt=target.with_suffix('.sha')
    if receipt.exists():
        old=json.loads(checked(target,receipt.read_text()))
        if old['plan']!=pin or old['key']!=row['sha256'] or [x['frame'] for x in old['rows']]!=list(keep):
            raise ValueError('Different checkpoint')
        return old
    capture=cv2.VideoCapture(str(video))
    values=[]
    anchor=datetime(2020,1,1,tzinfo=timezone.utc)
    try:
        for i in range(len(clock)):
            ok,bgr=capture.read()
            if not ok or bgr.shape[:2]!=(row['height'],row['width']):
                raise ValueError('Decode differs from archived timeline')
            if i not in keep:
                continue
            img=Image.fromarray(cv2.cvtColor(bgr,cv2.COLOR_BGR2RGB))
            img.thumbnail((1280,720))
            stream=BytesIO()
            img.save(stream,format='JPEG',quality=72,optimize=False)
            jpeg=stream.getvalue()
            exposure=anchor+timedelta(seconds=keep[i])
            # No temporal state may survive a five-exposure inference batch or cross clips.
            result=detector.analyze(jpeg,captured_at=exposure,scope_id=pin,
                                    source_id=row['sha256'],view_id=str(len(values)//5),threshold=.5)
            values.append(dict(frame=i,at=keep[i],sha=sha256(jpeg).hexdigest(),
                primary=result['smoke_probability'],secondary=result['secondary_score'],
                alarm=result['alarm'],follow=bool(result['follow_up']),category=result['category']))
        if capture.read()[0] or len(clock)!=row['decoded_frames']:
            raise ValueError('Unexpected frame count')
    finally:
        capture.release()
    output=dict(plan=pin,key=row['sha256'],rows=values)
    digest=save(target,output)
    temp=receipt.with_suffix('.part')
    temp.write_text(digest)
    temp.replace(receipt)
    return output


def report(clips,manifest):
    summary=[]
    for item,desc in zip(clips,manifest,strict=True):
        if item['key']!=desc['sha256']:
            raise ValueError('Different clip')
        samples=item['rows']
        summary.append(dict(file=desc['file'],samples=len(samples),category=desc['category'],
             first=next((s['at'] for s in samples if s['alarm']),None),
             follow=next((s['at'] for s in samples if s['follow']),None),
             alerts=sum(s['alarm'] for s in samples),max_score=max(s['primary'] for s in samples)))
    return summary


def run(src,dest,workers):
    import cv2
    import onnxruntime
    from generic_agents import smoke_detector, smoke_fixed_view
    from scripts import fire_bench
    inputs=json.loads(checked(src/'manifest.json',MANIFEST))
    if len({r['sha256'] for r in inputs})!=len(inputs):
        raise ValueError('Repeated clip')
    dest.mkdir(mode=0o700,exist_ok=True,parents=True)
    config=dict(manifest=MANIFEST,models=[fire_bench.PRIMARY,fire_bench.SECONDARY],threshold=.5,
                cv2=cv2.__version__,runtime=onnxruntime.__version__,
                code=[sha256(Path(x).read_bytes()).hexdigest() for x in
                      (__file__,smoke_detector.__file__,smoke_fixed_view.__file__)])
    pin=save(dest/'plan.json',config)
    with ProcessPoolExecutor(workers,initializer=start) as pool:
        jobs=[pool.submit(replay,(src,dest,r,pin)) for r in inputs]
        outputs=[]
        for i,job in enumerate(jobs):
            data=job.result()
            outputs.append(data)
            print(i+1,len(data['rows']),sum(v['alarm'] for v in data['rows']),flush=True)
    print(save(dest/'report.json',report(outputs,inputs)))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive',type=Path)
    parser.add_argument('dest',type=Path)
    parser.add_argument('--workers',type=int,default=7)
    args=parser.parse_args()
    run(args.archive.resolve(),args.dest,args.workers)

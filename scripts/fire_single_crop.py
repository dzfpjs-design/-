"""One additional pass at most. Screen on the full image before reading any incident metadata."""
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from hashlib import sha256
from time import perf_counter
import argparse
import json
import os

from generic_agents.smoke_sequence import _box, _aligned
from scripts.fire_bench import PRIMARY, SECONDARY, _read
from scripts.fire_bench_report import replay_inputs
from scripts.fire_state_archive import save


def propose(raw):
    # Fixed weak-signal rules from the watch. Don't consume a third detector.
    if raw['primary_or_review']:
        return None
    for box,score,minimum in [(raw['box'],raw['yolo11n'],.2),(raw['second_box'],raw['yolov8s'],.5)]:
        location=_box(box)
        if location and score>=minimum:
            x,y,u,v=location
            if (u-x)*(v-y)<=.06 and max(u-x,v-y)<=.5:
                return location
    return None


def window(location,width,height):
    x,y,u,v=location
    w,h=(width+1)//2,(height+1)//2
    left=max(0,min(width-w,round(((x+u)*width-w)/2)))
    top=max(0,min(height-h,round(((y+v)*height-h)/2)))
    return left,top,w,h


def project(shape,region,box):
    if not (place:=_box(box)):
        return None
    width,height=shape
    x,y,w,h=region
    a,b,u,v=place
    return [(x+w*a)/width,(y+h*b)/height,(x+w*u)/width,(y+h*v)/height]


def accepted(lead,response):
    return (response['score']>=.5 and bool(_box(response['box']))
            and _aligned(lead,response['box'],.4))


def infer(job):
    from scripts.fire_lens_detect import pair
    from generic_agents.smoke_detector import _decode
    root,sample,loc=job
    now=perf_counter()
    image=_decode(_read(root,sample))
    h,w=image.shape[:2]
    roi=window(loc,w,h)
    x,y,rw,rh=roi
    score,box=pair.primary(image[y:y+rh,x:x+rw].copy())
    return dict(key=sample['sha256'],score=score,box=project((w,h),roi,box),
                cost_ms=round((perf_counter()-now)*1000,2))


def run(root,workers):
    import cv2,onnxruntime
    from scripts.fire_lens_detect import init
    photos=root/'样本库'
    trial=root/'盲测/blind-v1'
    dest=root/'事故核对/单次放大'
    rows=list(replay_inputs(photos/'manifest.json',trial))
    jobs=[(photos,row,location) for row in rows if (location:=propose(row['prediction']))]
    plan=save(dest/'plan.json',dict(code=sha256(Path(__file__).read_bytes()).hexdigest(),
        benchmark=sha256((trial/'results.json').read_bytes()).hexdigest(),
        models=[PRIMARY,SECONDARY],opencv=cv2.__version__,onnxruntime=onnxruntime.__version__,
        proposals=[(row['sha256'],loc) for _,row,loc in jobs]))
    print('plan',plan,'extra',len(jobs),'frames',len(rows),flush=True)
    def completed(i,batch):
        file=dest/f'{i:04}.json'
        if not file.is_file():
            return None
        obj=json.loads(file.read_bytes())
        payload=obj['payload']
        digest=sha256(json.dumps(payload,sort_keys=True,separators=(',',':')).encode()).hexdigest()
        if (digest!=obj['check'] or payload['plan']!=plan
                or [v['key'] for v in payload['items']]!=[row['sha256'] for _,row,_ in batch]):
            raise ValueError('Mixed or damaged crop checkpoint')
        return payload['items']
    output=[]
    with ProcessPoolExecutor(workers,initializer=init) as pool:
        for i in range(0,len(jobs),16):
            batch=jobs[i:i+16]
            part=completed(i,batch)
            if part is None:
                payload=dict(items=list(pool.map(infer,batch)),plan=plan)
                digest=sha256(json.dumps(payload,sort_keys=True,separators=(',',':')).encode()).hexdigest()
                save(dest/f'{i:04}.json',dict(check=digest,payload=payload))
                part=completed(i,batch)
            output.extend(part)
    print('result',save(dest/'results.json',dict(plan=plan,results=output)))


if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('--workers',type=int,default=2)
    args=parser.parse_args()
    run(args.root.resolve(),args.workers)

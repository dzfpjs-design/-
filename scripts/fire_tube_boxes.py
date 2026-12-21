"""Replay the pinned specialist detector on already opened development images only."""
from concurrent.futures import ProcessPoolExecutor, as_completed
import json
import os
from pathlib import Path
import sys

from scripts import fire_bench as bench, fire_cite_score as cite, fire_short_score as short
from scripts.fire_cite_archive import check
from scripts.fire_occurrence_source import digest, publish, verified_json
from scripts.fire_stream_gaps import iou

LEGACY = 'aae757b899de1f4b643e8bfecc09277c5f4a3967170788e825d463812b1097a2'
INFER = dict(confidence_threshold=.1, image_size=1024, iou_nms=.2, pad_strategy='symmetric',
             pad_to_min_frames=6)


def inputs(short_dir, long_dir):
    images = verified_json(short_dir/'images.json',short.IMAGES)['entries']
    short_list = verified_json(short_dir/'selection.json',short.replay.SELECTION)['entries']
    all_views = verified_json(long_dir/'frames.json',cite.FRAMES)['entries']
    controls = verified_json(long_dir/'comparison.json',LEGACY)['records']
    chosen = {v['key']:all_views[v['key']] for v in controls if v['split'] in ('train','val')
              and v['retained'] and v['role']=='no_smoke'}
    check(len(chosen)==10 and len(short_list)==167 and not chosen.keys()&short_list.keys(),
          'Development cohort changed')
    sequences = {}
    for slot, entries in enumerate([short_list,chosen]):
        for key, entry in entries.items():
            times = entry['time']
            check(times==sorted(set(times)) and times[0]==0 and
                  all(b-a<=120 for a,b in zip(times,times[1:])), 'Discontinuous camera clock')
            frames = entry['frames'] if slot else [images[f] for f in entry['source']]
            rows = []
            for name,meta,t in zip(entry['source'],frames,times,strict=True):
                check(name.startswith(('pyronear2025/data/train/','pyronear2025/data/val/'))
                      and meta['file']==digest(name.encode())+'.jpg', 'Unexpected development member')
                rows.append(dict(t=t,sha=meta['sha256'],file=meta['file']))
            sequences[key] = dict(slot=slot,frames=rows)
    check(sum(len(row['frames']) for row in sequences.values())==1981, 'Missing development frames')
    return sequences


def read(folder, row):
    path = folder/'frames'/row['file']
    check(path.resolve()==path.absolute() and path.stat().st_size<=16_000_000, 'Invalid photograph')
    data = path.read_bytes()
    check(digest(data)==row['sha'], 'Changed exposure')
    return data


def suppress(candidates):
    kept = []
    for item in sorted(candidates,key=lambda one:-one['score']):
        if all(iou(v['box'],item['box'])<=INFER['iou_nms'] for v in kept):
            kept.append(item)
        if len(kept)==300:
            break
    return kept


def locations(output, size):
    import numpy as np
    height,width = size
    scale = INFER['image_size']/max(height,width)
    w,h = round(width*scale),round(height*scale)
    left,top = (INFER['image_size']-w)//2,(INFER['image_size']-h)//2
    proposed = []
    for j in np.flatnonzero(output[0,4].astype(np.float64)>=INFER['confidence_threshold']):
        x,y,bw,bh,score = map(float,output[0,:,j])
        coords = [(x-bw/2-left)/w,(y-bh/2-top)/h,(x+bw/2-left)/w,(y+bh/2-top)/h]
        check(np.isfinite(coords).all(), 'Invalid detector region')
        a,b,c,d = [max(0.,min(1.,v)) for v in coords]
        if a<c and b<d:
            proposed.append(dict(score=score,box=[a,b,c,d]))
    return suppress(proposed)


class Capture:
    """Collect the same ONNX output used for the benchmark's top region."""
    def __init__(self, session):
        self.session = session

    def run(self, *args):
        result = self.session.run(*args)
        self.raw = result[0]
        return result


def init(weight):
    import cv2
    global detector
    cv2.setNumThreads(1)
    detector = bench.Candidate(weight)
    detector.model = Capture(detector.model)


def detect(data):
    image = bench._decode(data)
    score,box = detector(image)
    boxes = locations(detector.model.raw,image.shape[:2])
    if score>=INFER['confidence_threshold'] and box:
        check(boxes and boxes[0]['score']==score and iou(boxes[0]['box'],box)>.99999,
              'Peak detector mismatch')
    return dict(score=score,peak=box,boxes=boxes)


def replay(folder,key,view,target,plan):
    path = target/(key+'.json')
    if path.exists():
        result = verified_json(path,json.loads(path.with_suffix('.sha').read_bytes()))
        check(result['plan']==plan and result['key']==key and len(result['rows'])==len(view['frames']),
              'Unexpected packet')
        for row,pred in zip(view['frames'],result['rows'],strict=True):
            check(pred['sha']==row['sha'] and row['t']==pred['t'],'Stale prediction')
            read(folder,row)
    else:
        rows = [dict(sha=row['sha'],t=row['t'],**detect(read(folder,row))) for row in view['frames']]
        publish(path,dict(key=key,rows=rows,plan=plan))
        publish(path.with_suffix('.sha'),dict_digest(path))
    return key,dict_digest(path)


def dict_digest(path):
    return digest(path.read_bytes())


def run(weight,short_dir,long_dir,out,workers):
    check(1<=workers<=5 and digest(weight.read_bytes())==bench.CANDIDATE,'Invalid runtime')
    sequences = inputs(short_dir,long_dir)
    out.mkdir(mode=0o700,exist_ok=True)
    check(out.resolve()==out.absolute() and not out.stat().st_mode&0o077,'Private directory required')
    publish(out/'inputs.json',sequences)
    publish(out/'plan.json',dict(input=dict_digest(out/'inputs.json'),weight=bench.CANDIDATE,infer=INFER,
                                 code=dict_digest(Path(__file__)),benchmark=bench._pin(),version=1,
                                 field_evidence=False,acceptance=False,training=False))
    plan = dict_digest(out/'plan.json')
    views = {}
    with ProcessPoolExecutor(max_workers=workers,initializer=init,initargs=(weight,)) as pool:
        jobs = [pool.submit(replay,(short_dir,long_dir)[v['slot']],k,v,out,plan)
                for k,v in sequences.items()]
        for result in as_completed(jobs):
            key,sha = result.result()
            views[key] = sha
            if len(views)%15==0:
                print(len(views),flush=True)
    publish(out/'index.json',dict(plan=plan,views=views))
    print('index',dict_digest(out/'index.json'))


if __name__=='__main__':
    os.umask(0o077)
    run(*map(Path,sys.argv[1:5]),int(sys.argv[5]))

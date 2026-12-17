"""Check archived, frozen smoke predictions against separate pixel-coordinate annotations.

Only read a reviewed JSON mapping of relative frame names to [left,top,right,bottom].
Optional tile review repeats only the frozen primary model on the labelled frames.
No workspace access or untrusted Python object deserialization.
"""
import argparse
from collections import defaultdict
import json
import math
import os
from pathlib import Path

from PIL import Image

from scripts.fire_bench import THRESHOLD, checksum, save
from scripts.fire_bench_report import replay_inputs

METHODS = {'yolo11n': 'box', 'yolov8s': 'second_box', 'yolo11s': 'candidate_box',
           'primary_or_review': 'review_box'}


def normalize(box, width=1, height=1):
    if (not isinstance(box, (list, tuple)) or len(box)!=4 or
            not all(type(x) in (int,float) and math.isfinite(x) for x in box)):
        raise ValueError('Invalid smoke rectangle')
    l,t,r,b = box
    if not (0 <= l < r <= width and 0 <= t < b <= height):
        raise ValueError('Rectangle outside image')
    return l/width,t/height,r/width,b/height


def overlap(first, second):
    l,t,r,b = first
    x,y,u,v = second
    common = max(0,min(r,u)-max(l,x))*max(0,min(b,v)-max(t,y))
    return common/((r-l)*(b-t)+(u-x)*(v-y)-common)


def measure(rows, boxes, size, *, omitted_groups=(), omitted_frames=(), tiles=None):
    events, matched, available, seen = set(), set(), set(), set()
    results = defaultdict(dict)
    details = []
    excluded = 0
    for row in rows:
        pred = row['prediction']
        name = row['file']
        fid = row['fire_id']
        if name in seen:
            raise ValueError('Repeated frame')
        seen.add(name)
        if row['group'] in omitted_groups or row['group']+'/'+Path(name).stem in omitted_frames:
            excluded += 1
            continue
        if row['t']<0 or row['truth']!=1:
            continue
        events.add(fid)
        if name not in boxes:
            continue
        truth = normalize(boxes[name], *size(name))
        matched.add(fid)
        early = row['t']<=60
        if early:
            available.add(fid)
        detail = dict(sha256=row['sha256'], event=fid, offset=row['t'], iou={})
        methods=METHODS
        if tiles is not None:
            crop=tiles[row['sha256']]
            pred={**pred,'crop':crop['score'],'crop_box':crop['box']}
            methods={**METHODS,'crop':'crop_box'}
        for method,field in methods.items():
            if method=='primary_or_review':
                hit = pred[method]
                if type(hit) is not bool:
                    raise ValueError('Invalid followup flag')
            else:
                if type(pred[method]) not in (int,float) or not 0<=pred[method]<=1:
                    raise ValueError('Invalid score')
                hit = pred[method]>=THRESHOLD
            score = 0.
            if hit and pred[field] is not None:
                score = overlap(normalize(pred[field]),truth)
            detail['iou'][method] = round(score,6) if hit else None
            result = results[method].setdefault(fid,dict(responded=False,loose=False,located=False,early=False))
            result['responded'] |= hit
            result['loose'] |= score>=.3
            result['located'] |= score>=.5
            result['early'] |= early and score>=.5
        if tiles is not None:
            both=results['dual_plus_crop'].setdefault(fid,dict(responded=False,loose=False,located=False,early=False))
            for k in both:
                both[k]=results['primary_or_review'][fid][k] or results['crop'][fid][k]
        details.append(detail)
    if not details:
        raise ValueError('No matching positive frames')
    return dict(positive_groups=len(events), labelled_groups=len(matched), labelled_early=len(available),
                omitted_frames=excluded, labelled_frames=len(details),
                methods={method:{key:sum(x[key] for x in items.values())
                    for key in ('responded','loose','located','early')} for method,items in results.items()},
                details=details)


def _start_detector(path):
    import cv2
    from scripts.fire_bench import PRIMARY, _Detector
    global detector
    cv2.setNumThreads(1)
    detector=_Detector(path,1280,PRIMARY)


def _crop(args):
    from datetime import datetime,timezone
    from scripts.fire_bench import _decode, _read
    from generic_agents.smoke_fixed_view import camera_view
    from generic_agents.smoke_sequence import SmokeFrame
    root,row=args
    stamp=datetime.fromtimestamp(row['timestamp'],timezone.utc)
    p=row['prediction']
    sample=SmokeFrame(row['fire_id'],row['site'],row['view'],row['sha256'],stamp,
                      p['yolo11n'],p['box'],p['yolov8s'],p['second_box'])
    view=camera_view(sample,_decode(_read(root,row)),detector=detector)
    # Select by confidence alone, before looking at reference coordinates.
    score,box=max(view.details,key=lambda d:d[0],default=(0.,None))
    return row['sha256'],dict(score=score,box=box)


def _replay_tiles(source,rows,labels,root,weights):
    from concurrent.futures import ProcessPoolExecutor
    from scripts.fire_bench import encode
    locked={}
    for path in (source/'events').glob('*.json'):
        event=json.loads(path.read_bytes())
        if checksum(encode(event['rows']))!=event['integrity']:
            raise ValueError('Changed tile outputs')
        for record in event['rows']:
            locked[record['sha256']]=record
    samples=[row for row in rows if row['file'] in labels]
    with ProcessPoolExecutor(max_workers=4,initializer=_start_detector,initargs=(weights,)) as pool:
        tiles=dict(pool.map(_crop,((root,s) for s in samples)))
    for row in samples:
        key=row['sha256']
        if (locked[key]['crop_score']!=tiles[key]['score'] or
                locked[key]['prediction']['baseline_review']!=row['prediction']['primary_or_review']):
            raise ValueError('Tile result differs from original trial')
    return tiles


def run(manifest, trial, annotations, output, groups, frames, tiles=None, primary=None):
    def size(name):
        # replay_inputs already checks containment, byte limits and frame SHA.
        with Image.open(manifest.parent/name) as image:
            return image.size
    raw = annotations.read_bytes()
    labels = json.loads(raw)
    if not isinstance(labels,dict):
        raise ValueError('Expected an annotation mapping')
    rows=list(replay_inputs(manifest,trial))
    if bool(tiles)!=bool(primary):
        raise ValueError('Supply both the locked tile trial and pinned primary detector')
    crops=_replay_tiles(tiles,rows,labels,manifest.resolve().parent,primary) if tiles else None
    result = measure(rows,labels,size,tiles=crops,
                     omitted_groups=set(groups.read_text().splitlines()),
                     omitted_frames=set(frames.read_text().splitlines()))
    result['inputs'] = {'annotations':checksum(raw),'manifest':checksum(manifest.read_bytes()),
                        'trial':checksum((trial/'results.json').read_bytes()),
                        'groups':checksum(groups.read_bytes()),'frames':checksum(frames.read_bytes())}
    save(output,result)
    print(json.dumps({k:v for k,v in result.items() if k not in ('details','inputs')}))


if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    for field in ('manifest','trial','annotations','output','groups','frames'):
        parser.add_argument(field,type=Path)
    parser.add_argument('--tiles',type=Path)
    parser.add_argument('--primary',type=Path)
    run(**vars(parser.parse_args()))

"""Development-only localization diagnosis at a fixed sampling grid over the entire frame."""
import argparse
import json
from pathlib import Path

import cv2
import numpy as np

from generic_agents.smoke_detector import _decode
from scripts.fire_camera_band import PINS, blocks
from scripts.fire_detector_grid import EDGES,CELLS,grid
from scripts.fire_native_coverage import covered, select
from scripts.fire_native_views import project
from scripts.fire_ridge_proposals import (PRIMARY,SECONDARY,Output,checked,checksum,datasets,
                                         observe,require,seal,source)
from scripts.fire_ridge_views import intersection


def regions(h,w,n):
    """No access to any event time or annotation. Visit every tile."""
    require(128<=h<=w<=4096 and n in (1,3))
    if n==1:
        yield 0,0,w,h
        return
    dx,dy = round(.40*w),round(.40*h)
    for y in (0,(h-dy)//2,h-dy):
        for x in (0,(w-dx)//2,w-dx):
            yield x,y,x+dx,y+dy


def convert(raw,edge,w,h):
    fitted = round(h*edge/w)
    x,y,bw,bh,score = raw.T
    y = y-(edge-fitted)//2
    boxes = np.column_stack(((x-bw*.5)/edge,(y-bh*.5)/fitted,(x+bw*.5)/edge,(y+bh*.5)/fitted))
    return np.column_stack((boxes.clip(0,1),score))


def observe_all(detector,image,n):
    h,w = image.shape[:2]
    bank,all_cells = [],[]
    for rect in regions(h,w,n):
        x,y,right,bottom = rect
        tile = np.ascontiguousarray(image[y:bottom,x:right])
        top = observe(detector,tile)
        bank.append(project(top,rect,h,w))
        pair = []
        for m,edge in zip((detector.primary,detector.secondary),EDGES,strict=True):
            cells = convert(grid(m.model.tensor,edge),edge,right-x,bottom-y)
            pair.append(project(cells,rect,h,w))
        all_cells.append(pair)
    return np.stack(bank),all_cells


def diagnose(bank,all_cells,box):
    # Rank all tiles jointly within each model. Cells are available for a
    # geometry bound only. Never use the nearest labelled box as a prediction.
    forecast = select(bank)
    ranks = []
    maximum = 0.
    strongest = None
    for model,total in enumerate(CELLS):
        cells = np.concatenate([pair[model] for pair in all_cells])
        require(len(cells)==total*len(all_cells))
        iou = intersection(cells,np.asarray([box]))[:,0]
        maximum = max(maximum,float(iou.max()))
        scores = cells[iou>=.50,4]
        if len(scores):
            ranks.append(int((cells[:,4]>=scores.max()).sum()))
            strongest = max(strongest or 0.,float(scores.max()))
    return dict(top_rank=min(ranks) if ranks else None,best_iou=maximum,strongest=strongest,
                **{name:covered(window,box) for name,window in forecast.items()})


def replay(root,encoded,dest):
    from generic_agents.fire_compute import load_detector
    cv2.setNumThreads(1)
    camera = load_detector('coreml')
    require([camera.primary.digest,camera.secondary.digest]==[PRIMARY,SECONDARY])
    for m in (camera.primary,camera.secondary):
        m.model = Output(m.model)
    folder,items = datasets(root,encoded)['timeline']
    decode = dest/'decode'/'timeline'
    index = json.loads(checked(decode/'index.json',PINS['timeline']))
    cards = [v for f,_ in blocks(items) for v in json.loads(checked(decode/f,index[f]))['items']]
    rows = []
    plan = dict(models=[PRIMARY,SECONDARY],source=checksum(Path(__file__).read_bytes()),input=PINS['timeline'])
    for i,(item,t,card) in enumerate(zip(items,source(root)['timeline'],cards,strict=True)):
        require(t['digest']==item['digest'] and t['stamp']==item['stamp'] and item['packet']==card['packet'])
        if t['box_status']!='annotated' or not t['box'] or not 0<=t['t']<=60:
            continue
        key = dest/'resolution'/f'{i:04}.json'
        if not key.exists():
            w,h = card['size']
            raw = checked(decode.parent/(card['packet']+'.rgb'),card['rgb'])
            original = cv2.cvtColor(np.frombuffer(raw,np.uint8).reshape(h,w,3),cv2.COLOR_RGB2BGR)
            small = _decode(checked(folder/(item['digest']+'.watch.jpg'),item['watch']))
            checks = {mode+str(n):diagnose(*observe_all(camera,frame,n),t['box'])
                      for mode,frame in (('native',original),('watch',small)) for n in (1,3)}
            seal(key,dict(plan=plan,watch=item['watch'],second=t['t'],checks=checks))
        card = json.loads(key.read_bytes())
        require(card['plan']==plan and card['watch']==item['watch'] and card['second']==t['t'])
        rows.append(card)
        if len(rows)%10==0:
            print('checked',len(rows),flush=True)
    require(len(rows)==34)
    first = [r for r in rows if r['second']<60]
    hard = [r for r in first if r['checks']['watch1']['top_rank'] is None]
    require(len(first)==18 and len(hard)==6)
    for part in (hard,first,rows):
        for arm in rows[0]['checks']:
            entries = [row['checks'][arm] for row in part]
            ranks = [e['top_rank'] for e in entries if e['top_rank']]
            print(len(part),arm,len(ranks),sum(r<=512 for r in ranks),
                  sum(e['paired'] for e in entries),sum(e['strong'] for e in entries))
    print(seal(dest/'resolution.json',rows))


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('root','encoded','dest'):
        parser.add_argument(arg,type=Path)
    options = parser.parse_args()
    replay(options.root,options.encoded,options.dest)

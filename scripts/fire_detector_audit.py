"""Offline paired audit. Labels are used only after predictions and decisions are frozen."""
import argparse
import json
from pathlib import Path

import numpy as np

from scripts import fire_detector_rank as rank
from scripts.fire_codec_train import earliest
from scripts.fire_detector_fields import GRID, references
from scripts.fire_detector_grid import CELLS, EDGES, restore
from scripts.fire_detector_score import BASE, checked, datasets, decide, matched, require, seal, source
from scripts.fire_ridge_views import intersection

LIMITS = (1,40,128,512,2048,8192,sum(CELLS))


def first_rank(part,edge,size,box):
    """Count ties as occupying every place through the end of that score bin."""
    w,h = size
    sh = round(h*edge/w)
    top = (edge-sh)//2
    boxes = part[:,:4].copy()
    boxes[:,:2] -= part[:,2:4]/2
    boxes[:,2:4] += boxes[:,:2]
    boxes[:,0:4:2] /= edge
    boxes[:,1:4:2] -= top
    boxes[:,1:4:2] /= sh
    good = part[intersection(boxes.clip(0,1),np.asarray([box]))[:,0]>=.5,4]
    return int(np.count_nonzero(part[:,4]>=good.max())) if len(good) else None


def recurrence(rows):
    """Earlier cues only. Repetition is a diagnostic, not a reason to suppress a box."""
    previous = {}
    hits,wrong,repeat_hit,repeat_wrong = 0,0,0,0
    for group,stamp,box,truth in sorted(rows,key=lambda row:row[:2]):
        if not box:
            continue
        prior = previous.setdefault(group,[])
        similar = any(0<stamp-t<=480 and matched(box,b)>=.5 for t,b in prior)
        if matched(box,truth)>=.5:
            hits += 1
            repeat_hit += int(similar)
        else:
            wrong += 1
            repeat_wrong += int(similar)
        prior.append((stamp,box))
    return dict(hit=hits,repeat_hit=repeat_hit,other=wrong,repeat_other=repeat_wrong)


def audit(root,encoded,dest,cpu,mps):
    archive = json.loads(checked(dest/'grid/index.json',GRID))
    base = json.loads(checked(encoded/'baseline.json',BASE))
    snapshots = []
    for device,pin in (('cpu',cpu),('mps',mps)):
        report = json.loads(checked(dest/('report-'+device+'.json'),pin))
        p = json.loads(checked(dest/('scores-'+device+'.json'),report['scores']))
        require(p['device']==device and report['baseline']==BASE and p['fields']==rank.LOCK)
        snapshots.append((p,report))
    (left,x),(right,y) = snapshots
    require(left['selection']==right['selection'] and left['script']==right['script'])
    require({k:v for k,v in x.items() if k!='scores'}=={k:v for k,v in y.items() if k!='scores'})
    truth = source(root)
    output = dict(grid=GRID,cpu=cpu,mps=mps,limits=LIMITS)
    for name,(_,items) in datasets(root,encoded).items():
        entry = output[name] = {}
        if name!='days':
            ranks = []
            seen = []
            lookup = references(items)
            for i,(item,t,cells) in enumerate(zip(items,truth[name],
                    restore(dest/'grid',name,items,archive[name]),strict=True)):
                require(item['group']==t['group'] and item['stamp']==t['stamp'])
                if not (t['box'] and 0<=t['t']<60):
                    continue
                parts = np.split(cells,[CELLS[0]])
                best = [first_rank(p,edge,item['size'],t['box']) for p,edge in zip(parts,EDGES,strict=True)]
                ranks.append(min((r for r in best if r),default=sum(CELLS)+1))
                seen.append(len(lookup[i]))
            entry.update(marked=len(ranks),counts_before=seen,possible=[sum(r<=n for r in ranks) for n in LIMITS])
        if name not in ('timeline','days'):
            continue
        labels = truth.get(name)
        origin = earliest(labels) if labels else None
        for arm in rank.ARMS:
            selected = []
            annotated = []
            prior = []
            different = 0
            for i,(b,cpu_row,mps_row) in enumerate(zip(base['scores'][name],left['scores'][name],
                                           right['scores'][name],strict=True)):
                require(items[i]['watch']==b['watch'])
                hd = [decide(b,score,x['threshold'])[arm] for score in (cpu_row,mps_row)]
                selected.append(bool(hd[0]['extra']))
                different += int(bool(hd[0]['extra'])!=bool(hd[1]['extra']))
                p = (items[i]['group'],items[i]['stamp'],hd[0]['extra'])
                if labels:
                    label = labels[i]
                    if label['box_status']=='annotated' and label['box']:
                        annotated.append((*p,label['box']))
                        for key in ('peak','extra','combined'):
                            different += int((matched(hd[0][key],label['box'])>=.5)!=
                                             (matched(hd[1][key],label['box'])>=.5))
                    if label['box_status']=='pre_onset' and label['stamp']<=origin[label['event']]-300:
                        prior.append((*p,None))
                else:
                    prior.append((*p,None))
            entry[arm] = dict(frames=len(selected),disagreements=different,added=sum(selected),
                              labeled=recurrence(annotated),background=recurrence(prior))
    return seal(dest/'audit.json',output)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('root','encoded','dest'):
        parser.add_argument(key,type=Path)
    for key in ('cpu','mps'):
        parser.add_argument('--'+key,required=True)
    opts = parser.parse_args()
    print(audit(opts.root,opts.encoded,opts.dest,opts.cpu,opts.mps))

"""Produce a private, read-only comparison from authenticated photos and scored selections."""
import argparse
import base64
from datetime import datetime
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from scripts import fire_springs_score as evaluation
from scripts import fire_multibox_regions as policy, fire_track_score as track
from scripts.fire_feature_maps import checked, digest, store
from scripts.fire_onset import require
from scripts.fire_onset_rank import iou


def row(frame, choices):
    boxes=frame['boxes']
    primary=choices['primary']
    combined=choices['all_strong']
    require(combined[:len(primary)]==primary, 'Lost original indication')
    baseline=track.match(boxes,primary) if boxes else {}
    match=track.match(boxes,combined) if boxes else {}
    marked=[]
    for i, box in enumerate(boxes or []):
        overlap=max((iou(box,entry['box']) for entry in combined),default=0.)
        marked.append(dict(box=box,primary=i in baseline,hit=i in match,best=round(overlap,4)))
    proposed=[]
    for j,item in enumerate(combined):
        target=next((i for i,p in match.items() if p==j),None)
        proposed.append(dict(box=item['box'],original=j<len(primary),target=target,
                             overlap=round(iou(boxes[target],item['box']),4) if target is not None else None))
    return dict(camera='LP' if frame['group']==evaluation.LP else 'OM',
                offset=frame['offset'], prior=frame['known'], labels=marked, regions=proposed)


def build(root,out,pin):
    folder=out/'springs'
    report=json.loads(checked(folder/'score.json',pin))
    saved=json.loads(checked(folder/'selections.json',report['selections']))
    study=evaluation.study
    sources=evaluation.source,study,policy,study.prior,study.runtime
    require(saved['procedure']==digest(Path(evaluation.__file__).read_bytes())
            and saved['code']==[digest(Path(m.__file__).read_bytes()) for m in sources],
            'Scoring software changed')
    frames, _, _=evaluation.load(root,out,saved['source'])
    photos={x['sha']:x['raw'] for x in evaluation.source.load(root,folder)}
    selections=saved['predictions']
    require(frames.keys()==selections.keys()==photos.keys(),'Unpaired observations')
    rows=[]
    for key,frame in frames.items():
        item=row(frame,selections[key])
        item['stamp']=frame['stamp']
        item['clock']=datetime.fromtimestamp(frame['stamp'],ZoneInfo('America/Los_Angeles')).strftime('%H:%M:%S')
        item['image']=base64.b64encode(photos[key]).decode('ascii')
        rows.append(item)
    for group, subset in [('known',[r for r in rows if r['prior']]),
                          ('added_multi',[r for r in rows if not r['prior'] and len(r['labels'])>1]),
                          ('added_single',[r for r in rows if not r['prior'] and len(r['labels'])==1])]:
        for name,key in [('primary','primary'),('all_strong','hit')]:
            expected=report['localized'][group][name]
            require(len(subset)==expected['frames']
                    and sum(len(r['labels']) for r in subset)==expected['truth']
                    and sum(t[key] for r in subset for t in r['labels'])==expected['hits'],
                    'Display and measured result disagree')
    template=Path(__file__).with_suffix('.html').read_text()
    payload=json.dumps(rows,allow_nan=False,separators=(',',':')).replace('<',r'\u003c')
    require(template.count('__EXPOSURES__')==1,'Template changed')
    return store(out/'烟羽定位对照.html',template.replace('__EXPOSURES__',payload).encode())


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('root',type=Path)
    parser.add_argument('output',type=Path)
    parser.add_argument('score')
    args=parser.parse_args()
    print(build(args.root,args.output,args.score))

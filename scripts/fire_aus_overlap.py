"""Exploratory spatial consistency after opening the smoke results. Not an independent test."""
from collections import Counter
from io import BytesIO
from itertools import combinations
import json
from pathlib import Path
import sys

from PIL import Image
import numpy as np

from scripts import fire_aus_replay as trial, fire_aus_audit as audit
from scripts.fire_extra_rule import agrees, small
from scripts.fire_feature_maps import seal, checked, digest
from scripts.fire_fresh_source import require


def hints(corners):
    require(len(corners)==4 and all(len(v)==3 for v in corners), 'Incomplete tile set')
    boxes = [(i,j,p,box) for i,crop in enumerate(corners) for j,(p,box) in enumerate(crop)
             if p>=.05 and small(box)]
    pools = {k:[] for k in ('same','cross','pair_cross')}
    for (i,a,p,x),(j,b,q,y) in combinations(boxes,2):
        if a==b or max(p,q)<.2 or not agrees(x,y):
            continue
        # A candidate must be geometrically visible inside both crops.
        center = [(x[0]+x[2]+y[0]+y[2])/4, (x[1]+x[3]+y[1]+y[3])/4]
        if not all(within(k,*center) for k in (i,j)):
            continue
        choice = (p*q,x if p>=q else y)
        pools['same' if i==j else 'cross'].append(choice)
        if i!=j and 2 not in (a,b):
            pools['pair_cross'].append(choice)
    return {k:max(v,key=lambda x:x[0])[1] if v else None for k,v in pools.items()}


def within(k,x,y):
    a,b,c,d=trial.VIEWS[k+1]
    return a<=x*trial.FULL[2]<=c and b<=y*trial.FULL[3]<=d


def read(path,pin):
    return json.loads(checked(path,pin))


def replay(root, control_pin):
    pos=root/'replay'
    index=read(pos/'scores.json',audit.SCORES)
    files=dict(index['files'])
    proposed={}
    for row,_ in trial.aus.images(root.parent,trial.SOURCE):
        key=row['sha256']
        reply=read(pos/key/'scores.json',files.pop(key))
        require(reply['sha']==key and reply['input']==index['input'],'Changed group')
        proposed[row['id']]=dict(group=row['group'],cohort=row['cohort'],boxes=hints(reply['views'][1:]))
    require(not files,'Missing positive')
    background=root/'controls'
    negative=read(background/'index.json',control_pin)
    remaining=dict(negative['files'])
    for clip in read(background/'views.json',negative['input'])['groups']:
        for item in clip['items']:
            key=item['key']
            reply=read(background/key/'scores.json',remaining.pop(key))
            require(reply['key']==key and reply['input']==negative['input'] and key not in proposed,
                    'Changed control')
            proposed[key]=dict(group=clip['kind'],cohort='stress',boxes=hints(reply['views']))
    require(not remaining and len(proposed)==190,'Missing exposure')
    tag=seal(root/'overlap.json',dict(protocol=digest(Path(__file__).read_bytes()),positive=audit.SCORES,
                                      controls=control_pin,proposed=proposed))
    counts={}
    for identity,record in proposed.items():
        for group in (record['group'],record['cohort']):
            stats=counts.setdefault(group,Counter())
            stats['n']+=1
            for method,box in record['boxes'].items():
                stats[method]+=int(bool(box))
    for key,raw in trial.aus.masks(root.parent,trial.SOURCE):
        record=proposed[key]
        with Image.open(BytesIO(raw)) as mask:
            pixels=np.asarray(mask)==255
        for group in (record['group'],record['cohort']):
            for method,box in record['boxes'].items():
                counts[group][method+'_center']+=audit.compare(pixels,box)['centered']
    print('overlap',seal(root/'overlap-report.json',dict(frozen=tag,counts=counts)))
    for group,values in counts.items():
        print(group,values['n'],*(str(values[k])+'/'+str(values[k+'_center'])
              for k in ('same','cross','pair_cross')))


if __name__=='__main__':
    replay(Path(sys.argv[1])/trial.aus.HOME,sys.argv[2])

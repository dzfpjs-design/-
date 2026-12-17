"""Construct plume association controls from prior public annotations, never from model outputs.

A cross-frame track is a proxy for visual continuity. No public archive used
here establishes per-box incident identity. Keep same_fire unset throughout.
"""
import argparse
from collections import Counter, defaultdict
from itertools import product
import json
import math
import os
from pathlib import Path

from scripts.fire_fresh import check, reconcile, yolo
from scripts.fire_fresh_source import catalog, read, freeze, require, sha
from scripts.fire_first_truth import ORIGINAL, TRUTH, verified


OLD='30151083a82e44134e73cecf99eca1b3d012410faa2de9ffc8d2d4199fa006cc'
EXTRA=('c4c1a92c5a75c804896a6859565e2219aa5e08cd41a54d0ba0917a8c767d8a1a',
       '207705066e39e6c302e1f621b0c394a27c2b8860cc45a7c1da9c9f2ebba7060d')
FRANCE=('8ed5730e135044c01135d4e2360eb585c3ed3c414545b1ac212489df2c7ac40f',
        '94e3b5a8b510ae61634e03507f6320dabebd8f5296727a3b277e61a9ccc0a6cc')
LP='20200806_SpringsFire_lp-w-mobo-c'
OM='20200806_SpringsFire_om-n-mobo-c'
BRISON='sdis-07_brison-20_2024-03-21'
# Fixed left/right regions identified by terrain in the actual archival sequence,
# not IoU, trajectory estimates or the order in which annotations were stored.
# Exclude later merged columns in the Lyons Peak record.
WINDOWS=(
    (LP,(120,180,240),((.25,.29),(.295,.32))),
    (LP,(360,421,480),((.25,.29),(.295,.32),(.54,.58))),
    (OM,(480,540,600),((.40,.45),(.55,.61))),
    (BRISON,(1711010805,1711011075,1711011315),((.49,.57),(.9,.97))),
)
REVIEWED_IMAGES={LP:'a3c3b082ef4891eb00bd2b0ca6401ce80cb2a728460c9ca3a3a913c34a619baa',
                 OM:'0075334a40f2fcd142425ea413e111e2006ca4a97715048a16775343ec4e6cbd'}
RELEASE_LABELS={LP:'0bdd5998bb55c9b4d8b8ef3601f961e5223a871e2fc9250d0fb44c85e2a84bf8',
                OM:'66883ca7e775f93e09a8c6bdcc824e6277d6c87dafec3f55e9af83e0c303a026'}


def rectangle(b):
    require(isinstance(b,list) and len(b)==4 and all(type(v) in (float,int) and math.isfinite(v) for v in b),
            'Malformed annotation')
    require(0<=b[0]<b[2]<=1 and 0<=b[1]<b[3]<=1,'Invalid normalized extent')
    return b


def photo(root,folder,row,pool,boxes):
    path=(folder/row['file']).resolve()
    require(path.is_relative_to(folder.resolve()) and path.is_relative_to(root),'Unexpected file')
    verified(path,row['digest'])
    return dict(group=row['group'],site=row['site'],stamp=row['stamp'],file=str(path.relative_to(root)),
                size=row['size'],digest=row['digest'],pool=pool,boxes=[rectangle(b) for b in boxes])


def records(root):
    corpus=root/'样本库'
    history=root/'烟羽专用训练/history/timeline.json'
    verified(history,OLD)
    for row in read(history):
        if row['box_status']=='annotated':
            yield photo(root,corpus,row,'history',[row['box']])
    new=root/'新增序列/hpwren'
    for path,pool,pins in ((new,'fresh',(ORIGINAL,TRUTH)),(root/'首分钟补标/extra','extra',EXTRA)):
        a,b=path/'inputs.json',path/'truth/labels.json'
        verified(a,pins[0])
        verified(b,pins[1])
        for r,t in zip(read(a),read(b),strict=True):
            require(r['digest']==t['digest'],'Wrong label identity')
            if t['box_status'] in ('annotated','multiple'):
                yield photo(root,path,r,pool,t['boxes'])
    # Use full-size originals for concurrent cases. These two views were
    # excluded from the 701-frame split; do not silently add to that score.
    raw=read(new/'truth/raw-progress.json')
    for group in (LP,OM):
        directory=new/'truth'/group
        seq=catalog((directory/'index.html').read_text())
        verified(directory/'labels.json',RELEASE_LABELS[group])
        annotations=read(directory/'labels.json')
        images=reconcile(seq,read(directory/'images.json'),annotations)
        by_time={v['stamp']:v for v in raw if v['group']==group}
        wanted={v for g,ts,_ in WINDOWS if g==group for v in ts}
        selected=sorted((seq[t]['stamp'],by_time[seq[t]['stamp']]['digest']) for t in wanted)
        require(sha(json.dumps(selected).encode())==REVIEWED_IMAGES[group],'Concurrent exposure drift')
        for t in sorted(wanted):
            ref=seq[t]
            row=by_time[ref['stamp']]
            require(row['path']==sha((group+'/'+ref['name']).encode())+'.jpg','Image clock mismatch')
            (size,_),=check([row],images,new)
            info=dict(row,site=group.split('_')[-1].split('-')[0],size=size,file='originals/'+row['path'])
            yield dict(photo(root,new,info,'concurrent',yolo(annotations[str(row['stamp'])])),offset=t)
    folder=root/'追加日期'
    for key,pin in zip(('inputs','labels'),FRANCE,strict=True):
        verified(folder/(key+'.json'),pin)
    for r,t in zip(read(folder/'inputs.json'),read(folder/'labels.json'),strict=True):
        require(r['digest']==t['digest'],'French label mismatch')
        if r['group']==BRISON and r['stamp'] in WINDOWS[-1][1]:
            yield dict(photo(root,folder,r,'long_gap',t['boxes']),offset=r['stamp'])


def locate(row,bands):
    require(len(row['boxes'])==len(bands),'Missing simultaneous object')
    assigned=[]
    for lo,hi in bands:
        found=[i for i,b in enumerate(row['boxes']) if lo<(b[0]+b[2])/2<hi]
        require(len(found)==1,'Crossing or ambiguous columns')
        assigned.append(found[0])
    for i,j in zip(assigned,assigned[1:]):
        require(row['boxes'][i][2]<row['boxes'][j][0],'Overlapping columns')
    return assigned


def edge(a,i,b,j,positive,basis,witness):
    require(a['group']==b['group']==witness['group'] and a['site']==b['site']==witness['site']
            and a['size']==b['size']==witness['size'] and a['pool']==b['pool']==witness['pool'],
            'Mixed camera view')
    require(len({p['digest'] for p in (a,b,witness)})==3 and a['stamp']<b['stamp']
            and len({p['stamp'] for p in (a,b,witness)})==3,'Repeated or reversed frame')
    def endpoint(r,k):
        return dict(digest=r['digest'],stamp=r['stamp'],index=k,box=r['boxes'][k])
    return dict(group=a['group'],pool=a['pool'],dt=b['stamp']-a['stamp'],a=endpoint(a,i),b=endpoint(b,j),
                same_plume=positive,same_fire=None,basis=basis,witness=witness['digest'])


def concurrent(rows,bands):
    require(len(rows)==3,'Need three frames')
    lanes=[locate(r,bands) for r in rows]
    for i in range(2):
        for first,second in product(range(len(bands)),repeat=2):
            a,b=rows[i:i+2]
            require(0<b['stamp']-a['stamp']<=300,'Invalid interval')
            yield edge(a,lanes[i][first],b,lanes[i+1][second],first==second,
                       'separated_columns',rows[2 if i==0 else 0])


def chain(triple):
    """Secondary single-plume controls only. Do not claim track IDs from one box per frame."""
    if len(triple)!=3 or any(len(r['boxes'])!=1 for r in triple):
        return False
    if not all(48<=b['stamp']-a['stamp']<=72 for a,b in zip(triple,triple[1:])):
        return False
    # Require a common plausible origin region across all three annotations.
    boxes=[r['boxes'][0] for r in triple]
    return all(max(b[i] for b in boxes)<min(b[i+2] for b in boxes) for i in (0,1))


def assemble(rows):
    groups=defaultdict(list)
    require(len({r['digest'] for r in rows})==len(rows),'Repeated source photo')
    require(len({(r['group'],r['stamp']) for r in rows})==len(rows),'Duplicate camera clock')
    for row in rows:
        groups[row['group']].append(row)
    pairs=[]
    for group,ts,bands in WINDOWS:
        lookup={r['offset']:r for r in groups[group]}
        pairs.extend(concurrent([lookup[t] for t in ts],bands))
    for group,seq in sorted(groups.items()):
        if group in (LP,OM,BRISON):
            continue
        seq.sort(key=lambda r:r['stamp'])
        for i in range(len(seq)-1):
            if chain(seq[i:i+3]):
                witness=seq[i+2]
            elif i and chain(seq[i-1:i+2]):
                witness=seq[i-1]
            else:
                continue
            pairs.append(edge(seq[i],0,seq[i+1],0,True,'three_box_proxy',witness))
    return pairs


def build(root,work):
    root=root.resolve()
    work.mkdir(parents=True,exist_ok=True)
    frames=sorted(records(root),key=lambda row:(row['group'],row['stamp']))
    pairs=assemble(frames)
    inputs=[{k:r[k] for k in ('group','site','file','size','digest','stamp')} for r in frames]
    unique={(p['a']['digest'],p['a']['index'],p['b']['digest'],p['b']['index']) for p in pairs}
    require(len(unique)==len(pairs),'Repeated tracking edge')
    counts=Counter((p['pool'],p['same_plume']) for p in pairs)
    for name,items in (('inputs',inputs),('annotations',frames),('pairs',pairs)):
        freeze(work/(name+'.json'),items)
    lock={n:sha((work/(n+'.json')).read_bytes()) for n in ('inputs','annotations','pairs')}
    freeze(work/'lock.json',dict(files=lock,physical_fire_ids=0,counts=[[*k,n] for k,n in sorted(counts.items())]))
    print(len(frames),len(pairs),counts,lock['pairs'])


if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('work',type=Path)
    build(**vars(parser.parse_args()))

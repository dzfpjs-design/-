"""Evaluate only after exposure-level scoring and preserve all base review locations."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path

from scripts import fire_motion_frames as clips,fire_motion_replay as replay
from scripts import fire_dense_gallery as dense,fire_feature_gallery as photos
from scripts import fire_crop_localization as archive
from scripts.fire_onset_rank import iou
from scripts.fire_onset import read,require,serialize,fingerprint

SILENT='9d4c9cfa5acbf677f3ff1fac6509d30649f4a9cad0080093bc2db91c05881616'
REFERENCE='91ef3b05df3c1387f24b8e423b003ff0cb34e90240b9da23bb3094eb5d11aa65'
POLICIES=('base',*replay.TRIALS,'joint')


def align(image,result,record,cutoff):
    key=image['digest']
    require(record['key']==result['key']==key,'Different image')
    require(all(record.get(k,image[k])==image[k] for k in ('group','stamp')),'Different camera or stamp')
    base=record['base']
    require(base is None or photos.valid(base),'Invalid baseline')
    outputs={k:(v['box'] if v['score']>cutoff else None) for k,v in result['scores'].items()}
    default={k:None for k in replay.TRIALS}
    signals=dict(default,**outputs,base=base,joint=base or outputs.get('ordered'))
    return dict(record,group=image['group'],stamp=image['stamp'],state=result['state'],signals=signals,
                scores=result['scores'])


def valid(row,box):
    return bool(box and any(iou(t,box)>=.5 for t in row['truth']))


def archived(rows,method,silent):
    items=[dict(r,reported=r['signals'][method]) for r in rows]
    metrics=archive.assess(items)
    early=[r for r in items if r['truth'] and 0<=r['seconds']<=60]
    report={k:metrics[k] for k in ('views','hits','early_hits','early_views','early_no_prior','prior','pre',
                                   'daily','daily_hints','spans','new_spans')}
    hit=metrics['early_seconds']
    report.update(strict=sum(t<60 for t in hit.values()),
                  strict_no_prior=sum(t<60 and k not in metrics['prior_groups'] for k,t in hit.items()),
                  recovered=len(set(hit)&silent),triggered=len({r['group'] for r in early if r['reported']}),
                  silent_triggered=len({r['group'] for r in early if r['reported']} & silent),
                  missing=dict(Counter(r['state'] for r in early)),early_seconds=hit)
    return report


def day(rows,method):
    items=[dict(r,reported=r['signals'][method]) for r in rows]
    spans=archive.episodes(items)
    return dict(frames=sum(bool(r['reported']) for r in items),episodes=len(spans),
                extra_episodes=sum(not z['had_base'] for z in spans),
                longest=max((z['end']-z['start'] for z in spans),default=None))


def diagnostic(rows,key):
    """Truth is used only to inspect the previously selected maximum, never choose a location."""
    early=[r for r in rows if r['truth'] and 0<=r['seconds']<=60]
    def flag(row,rule):
        pred=row['scores'].get(key)
        return pred and rule(row,pred['box'])
    def centered(row,box):
        cx,cy=(box[0]+box[2])/2,(box[1]+box[3])/2
        return any(a<=cx<=c and b<=cy<=d for a,b,c,d in row['truth'])
    def count(rule):
        return len({r['group'] for r in early if flag(r,rule)})
    return dict(located=count(valid),centered=count(centered),
                touched=count(lambda r,b:any(iou(b,t)>0 for t in r['truth'])))


def audit(root,seal):
    home=root/clips.HOME
    out=home/'replay'
    signature=clips.source.file_sha(out/'plan.json')
    pins={p:clips.source.file_sha(out/(p+'.json')) for p in replay.PARTS}
    require(fingerprint(serialize(pins))==seal,'Predictions do not match frozen run')
    protocol=read(out/'plan.json')
    require(replay.recipe(root,protocol['device'])==protocol,'Inputs or replay implementation changed')
    incidents=read(root/'高敏烟雾/first-minute.json',SILENT)['groups']
    silent={s['group'] for s in incidents if s['state']=='silent'}
    history=read(root/'时序特征定位/audit.json',photos.AUDIT)['rows']
    previous=read(root/'季节值守/对照汇总.json',dense.PROOF)
    separate=read(home/'reference/predictions.json',REFERENCE)
    plan=read(home/'reference/plan.json',separate['plan'])
    require(plan['frozen']==replay.SELECTED,'Not the same frozen evaluation')
    old=[]
    days={}
    seen=set()
    for part in replay.PARTS:
        frames,entries=clips.read(root,part)
        bundle=read(out/(part+'.json'),pins[part])
        require(bundle['plan']==signature,'Mismatched scoring scheme')
        preds=bundle['rows']
        replay.check(entries,preds)
        if part in clips.maps.SOURCES:
            records=[r for r in history if r['part']==part]
        elif part=='reserved':
            records=separate['rows']
        else:
            rel='固定机位/双模型/'+part+'.json'
            records=read(root/'季节值守'/rel,previous['sources'][rel])['rows']
        rows=[align(r,s,b,protocol['cutoff']) for r,s,b in zip(frames,preds,records,strict=True)]
        for r in rows:
            require(r['key'] not in seen,'Duplicate exposure')
            seen.add(r['key'])
        if part in clips.maps.SOURCES:
            old.extend(rows)
        else:
            days[part]=dict(length=len(rows),validity=dict(Counter(r['state'] for r in rows)),
                methods={k:day(rows,k) for k in POLICIES})
    return dict(pin=seal,images=len(seen),cutoff=protocol['cutoff'],days=days,
                archive={k:archived(old,k,silent) for k in POLICIES},
                unthresholded={k:diagnostic(old,k) for k in replay.TRIALS})


if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('seal')
    args=parser.parse_args()
    root=args.root.resolve()
    print(clips.maps.seal(root/clips.HOME/'summary.json',audit(root,args.seal)))

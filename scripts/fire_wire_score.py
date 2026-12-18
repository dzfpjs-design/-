"""Compare only previously sealed camera decisions with independently archived boxes."""
import json
from pathlib import Path
import sys

from scripts.fire_alert_video import checked,save
from scripts.fire_onset import require
from scripts.fire_onset_rank import iou
from scripts.fire_wire_compare import candidate,assess,POLICY


def summary(rows):
    marked=[r for r in rows if r['truth']]
    def matched(row,key):
        return any(iou(row.get(key),target)>=.5 for target in row['truth'])
    main={r['group'] for r in marked if matched(r,'main')}
    support={r['group'] for r in marked if matched(r,'extra')}
    added=[r for r in marked if r['extra']]
    return dict(n=len(rows),groups=len({r['group'] for r in rows}),
                calls=sum(r['call'] for r in rows),alarms=sum(r['alarm'] for r in rows),
                cues=sum(bool(r['extra']) for r in rows),matched_main=len(main),
                matched_extra=len(support),new_groups=len(support-main),
                accurate_cues=sum(matched(r,'extra') for r in added),
                far_cues=sum(max(iou(r['extra'],b) for b in r['truth'])<.1 for r in added))


def report(root,dest,pin):
    from scripts import fire_auxiliary_score as archive
    sealed=json.loads(checked(dest/'sealed.json',pin))
    plan=json.loads(checked(dest/'plan.json',sealed['plan']))
    require(plan['source']==archive.FRAMES and plan['policy']==POLICY,'Changed source')
    events,controls=archive.join(root)
    rows=events+controls
    outputs=[]
    for name,digest in sorted(sealed['parts'].items()):
        require(Path(name).name==name,'Invalid part')
        block=json.loads(checked(dest/name,digest))
        require(block['plan']==sealed['plan'],'Different model or input archive')
        outputs.extend(block['rows'])
    for truth,value in zip(rows,outputs,strict=True):
        require(truth['key']==value['key'],'Wrong exposure')
        truth.update(alarm=value['primary']>=POLICY['peak'],call='extra' in value,
                     main=value['box'] if value['primary']>=POLICY['peak'] else None,extra=None)
        require(truth['call']==bool(candidate([value])),'Changed admission')
        if truth['call'] and assess([value],[0],1,{0:value['extra']})[0]['review']:
            truth['extra']=value['extra']['box']
    marked=[r for r in events if r['truth']]
    for r in controls:
        r['truth']=[]
    return dict(input=pin,marked=summary(marked),early=summary([r for r in marked if 0<=r['t']<=60]),
                before=summary([r for r in events if r['kind']=='pre_onset']),
                unconfirmed=summary([r for r in events if not r['truth'] and r['kind']!='pre_onset']),
                controls=summary(controls),by_part={part:summary([r for r in controls if r['part']==part])
                    for part in sorted({r['part'] for r in controls})})


if __name__=='__main__':
    root,dest=map(Path,sys.argv[1:3])
    result=report(root,dest,sys.argv[3])
    print(save(dest/'score.json',result))
    for group,values in result.items():
        if group not in ('input','by_part'):
            print(group,values)

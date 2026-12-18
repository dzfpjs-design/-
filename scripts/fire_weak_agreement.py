"""Retrospective check only. Preserve all stronger decisions and existing weak hints."""
import argparse
import os
from pathlib import Path

from generic_agents.fire_watch_focus import compact
from generic_agents.smoke_sequence import _aligned
from scripts import fire_auxiliary_score as compare
from scripts.fire_onset import require, read, fingerprint
from scripts.fire_onset_rank import iou

HOME='辅助烟羽定位'
BASELINE='ed1ba12de707896e4b5ccbaf22419169d2a4e19e4a36d2880b4839444a3129f1'
ORIGINAL='732587fdeeb5413c9158c58e752443fc45d48c87d88f6d96a6af9c60a967124d'


def eligible(p,s):
    return .2<=p<.5 and .2<=s<.5


def agreement(p,s,a,b):
    if eligible(p,s) and compact(a) and compact(b) and _aligned(a,b):
        return a


def recover(root):
    from generic_agents.fire_compute import load_detector
    from generic_agents.smoke_detector import _decode
    from scripts.fire_bench import PRIMARY,SECONDARY
    archive=compare.archive
    net=load_detector('cpu')
    require([net.primary.digest,net.secondary.digest]==[PRIMARY,SECONDARY],'Detector changed')
    source=read(root/HOME/'frames.json',compare.FRAMES)['rows']
    candidates,excluded={},{}
    old=archive.saved(root)
    primary={s['key']:s['primary'] for part in ('timeline','fresh')
             for s in row_list(root,part)}
    for r in source:
        p,s=r['score'],r['aux'] if r['aux'] is not None else r['restored']
        if r['base'] or not eligible(p,s):
            continue
        key=r['key']
        a=primary.get(key)
        b=old.get(key,{}).get('box') or r.get('aux_box')
        x,y=p,s
        if a is None or b is None:
            image=_decode(archive.clips.maps.checked(root/r['file'],key))
            if a is None:
                x,a=net.primary(image)
            if b is None:
                y,b=net.secondary(image)
        if (x,y)!=(p,s):
            excluded[key]=dict(part=r['part'],reference=[p,s],observed=[x,y])
            continue
        candidates[key]=[a,b]
    print('matched',len(candidates),'excluded',len(excluded),flush=True)
    return archive.clips.maps.seal(root/HOME/'weak_boxes.json',dict(source=compare.FRAMES,rows=candidates,
                                                                 excluded=excluded))


def row_list(root,part):
    source=compare.archive.timing.archive
    rows=source.read(root,source.SOURCES[part][2])
    return rows if isinstance(rows,list) else rows.get('rows',rows.get('records'))


def evaluate(root,pin):
    from scripts import fire_peak_results as archive,fire_alertcalifornia as cal
    baseline=read(root/HOME/'score.json',BASELINE)
    restored=read(root/HOME/'weak_boxes.json',pin)
    candidates=dict(restored['rows'])
    require(restored['source']==compare.FRAMES,'Archive changed')
    events,days=compare.join(root)
    require(compare.timing(events)==baseline['event'],'Changed baseline')
    # Core ML was used for the historical timeline. Never tolerate or round a
    # CPU score difference. Recover the exact original outputs by photo hash.
    folder=root/'事故核对/单次放大定位'
    original=read(folder/'coreml.json',ORIGINAL)
    protocol=read(folder/'supplement.json',original['plan'])
    timing=compare.archive.timing
    require(protocol['models']==[timing.PRIMARY,timing.SECONDARY]
            and protocol['original_provider']=='coreml'
            and original['sha']==timing.archive.digest(original['rows']),'Invalid original detector')
    saved=compare.archive.saved(root)
    source={v['key']:v for v in events}
    for key,missing in restored['excluded'].items():
        v=source[key]
        a=original['rows'][key]
        b=saved.get(key) or dict(score=v['restored'],box=v['aux_box'])
        require(key not in candidates and v['part']=='timeline' and
                [a['score'],b['score']]==missing['reference']==[v['score'],v.get('restored',v['aux'])],
                'Could not match original scores')
        candidates[key]=[a['box'],b['box']]
    require(set(candidates)=={v['key'] for v in events+days
                if not v['base'] and eligible(v['score'],v.get('restored',v['aux']))},'Incomplete comparison')
    additions=[]
    for r in events+days:
        if r['key'] not in candidates:
            continue
        require(not r['base'] and not r['cue'],'Would replace stronger cue')
        a,b=candidates[r['key']]
        s=r['aux'] if r['aux'] is not None else r['restored']
        area=agreement(r['score'],s,a,b)
        if area:
            r['cue']=area
            additions.append(r['key'])
    changed=compare.timing(events)
    daily=[x['key'] for x in days if x['key'] in additions]
    awf=archive.join(root)
    affected=[]
    for x in awf:
        if x['base']:
            continue
        area=agreement(x['score'],x['aux'],x['primary'],x['secondary'])
        if area:
            ratio,center=archive.quality(area,x['truth'])
            affected.append(dict(key=x['key'],annotated=bool(x['truth']),center=center,iou=ratio))
    sample=root/cal.HOME
    study=read(sample/'comparison.json','24c8b8240d12945d9b1c055cd9aace63f026931d01b1d5c2b2c2ebaef0326343')
    marks=read(sample/'alert-source.json',cal.SOURCE)['events']
    live=read(sample/'detector.json',study['detector'])['rows']
    inputs=read(sample/'inputs.json',read(sample/'protocol.json',study['protocol'])['inputs'])
    trial=[]
    for v,p in zip(inputs,live,strict=True):
        require(v['digest']==p['key'],'Wrong photo')
        if p['base'] or p['extra']:
            continue
        area=agreement(p['primary'],p['secondary'],p['primary_box'],p['secondary_box'])
        if area:
            regions=[[a/b for a,b in zip(t['xyxy'],(640,360,640,360),strict=True)]
                     for t in marks[v['group']]['areas'] if v['frame'] in t['frames']]
            trial.append(dict(group=v['group'],frame=v['frame'],ratio=max((iou(area,t) for t in regions),default=None)))
    clips=[]
    for k,m in baseline['clips'].items():
        e=next(r for r in read(root/'连续视频/FIRESENSE/manifest.json',compare.MOVIES) if r['file']==k)
        rows=read(root/'连续视频/跨批复核二'/(e['sha256']+'.json'))['rows']
        clips.append(dict(file=k,category=m['category'],hits=sum(bool(agreement(r['score'],r['secondary'],
                    r['box'],r['secondary_box'])) for r in rows if not r['follow'])))
    return dict(inputs=pin,prior=BASELINE,summary=changed,added=additions,days=daily,
                exact_recovery=sorted(restored['excluded']),original=ORIGINAL,
                external=affected,alertcalifornia=trial,clips=clips)


if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('--score')
    args=parser.parse_args()
    root=args.root.resolve()
    if args.score:
        print(compare.archive.clips.maps.seal(root/HOME/'agreement-complete.json',evaluate(root,args.score)))
    else:
        print(recover(root))

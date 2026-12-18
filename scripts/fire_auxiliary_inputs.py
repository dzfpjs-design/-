"""Restore only missing auxiliary locations for the existing camera archive. No live endpoints."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache
import os
from pathlib import Path

from scripts import fire_motion_frames as clips, fire_event_timing as timing
from scripts.fire_onset import read, require, serialize, fingerprint

HOME = '辅助烟羽定位'
TIMELINE = '4073ec84b8ea1270f2927d225da3a355706f82664b623deb67b27395555ddbd7'
SEASON = '64c21288a6dfa1d5c7130c9eea0e4442e5c3af1171a8f807c9934b5fae462de5'
DAY = '91ef3b05df3c1387f24b8e423b003ff0cb34e90240b9da23bb3094eb5d11aa65'
PARTS = (*timing.PARTS,'clear','watch',*clips.shift.PARTS,'reserved')


def archive(root):
    original = read(root/'告警时刻复核/frames.json',TIMELINE)
    season = read(root/'季节值守/对照汇总.json',SEASON)
    seen = set()
    for part in PARTS:
        folder,images = clips.dataset(root,part)
        if part in timing.PARTS:
            scores = [s for s in original if s['part']==part]
        elif part in ('clear','watch'):
            batch = timing.archive.read(root,timing.archive.SOURCES[part][2])['records']
            scores = [dict(key=s['key'],alarm=s['alarm'],score=s['primary'],aux=s['secondary'],
                           box=s['dual'],group=s['group'],stamp=s['stamp']) for s in batch]
        else:
            if part=='reserved':
                batch = read(root/clips.HOME/'reference/predictions.json',DAY)['rows']
            else:
                name = '固定机位/双模型/'+part+'.json'
                batch = read(root/'季节值守'/name,season['sources'][name])['rows']
            scores = [dict(key=s['key'],alarm=s['alarm'],score=s['score'],aux=s['aux'],box=s['base']) for s in batch]
        for photo,s in zip(images,scores,strict=True):
            key = photo['digest']
            require(key==s['key'] and key not in seen and all(s.get(k,photo[k])==photo[k]
                    for k in ('stamp','group')), 'Mixed source, clock or duplicate photo')
            require(s['alarm']==(s['score']>=.5) and (not s['alarm'] or s['box']), 'Changed alert')
            seen.add(key)
            yield dict(key=key,part=part,stamp=photo['stamp'],group=photo['group'],
                       file=str((folder/photo['file']).resolve().relative_to(root)),
                       base=s['box'],alarm=s['alarm'],aux=s['aux'],score=s['score'])
    require(len(seen)==12685,'Incomplete camera archive')


def saved(root):
    """Use the original detector boxes where the archive supplies them."""
    source = timing.archive
    timeline = source.read(root,source.SOURCES['timeline'][1])
    known = source.extra_references(root,{i['digest'] for i in timeline})
    restored = {}
    for file in (root/'事故核对/单次放大定位/missing').glob('*.json'):
        for row in read(file)['rows']:
            require(row['key'] not in known and row['key'] not in restored, 'Collision in references')
            restored[row['key']] = row
    require((source.digest(known),source.digest(restored))==timing.AUX,'Changed restored scores')
    fresh = source.read(root,source.SOURCES['fresh'][2])
    records = fresh if isinstance(fresh,list) else fresh.get('rows',fresh.get('records'))
    return {**known,**restored,**{s['key']:dict(score=s['scores'][1],box=s['secondary']) for s in records}}


@lru_cache(maxsize=1)
def detector():
    from generic_agents.fire_compute import load_detector
    import cv2
    cv2.setNumThreads(1)
    pair = load_detector('cpu')
    require([pair.primary.digest,pair.secondary.digest]==[timing.PRIMARY,timing.SECONDARY],'Model changed')
    return pair.secondary


def restore(job):
    from generic_agents.smoke_detector import _decode
    root,pin,number,items = job
    path = root/HOME/'locations'/f'{number:04d}.json'
    if not path.exists():
        rows = []
        for key,name in items:
            frame = clips.maps.checked(root/name,key)
            score,box = detector()(_decode(frame))
            rows.append(dict(key=key,score=score,box=box))
        clips.maps.seal(path,dict(pin=pin,rows=rows))
    part = read(path)
    require(part['pin']==pin and [s['key'] for s in part['rows']]==[k for k,n in items], 'Shifted checkpoint')
    return part['rows']


def run(root):
    import cv2,onnxruntime
    known = saved(root)
    frames = list(archive(root))
    # Do not impute missing score below threshold. The older timeline lacks
    # some auxiliary scores, including those paired with a primary alarm.
    targets = [r for r in frames if r['aux'] is None or (not r['base'] and r['aux']>=.5)]
    jobs = [(r['key'],r['file']) for r in targets if r['key'] not in known]
    home = root/HOME
    signature = clips.maps.seal(home/'plan.json',dict(timeline=TIMELINE,season=SEASON,day=DAY,
        input=fingerprint(serialize(frames)),jobs=jobs,net=timing.SECONDARY,threshold=.5,
        runtime=[cv2.__version__,onnxruntime.__version__]))
    print('frames',len(frames),'recover',len(jobs),'cached',len(targets)-len(jobs),flush=True)
    with ProcessPoolExecutor(6) as pool:
        for chunk in pool.map(restore,[(root,signature,i,jobs[i:i+24]) for i in range(0,len(jobs),24)]):
            for result in chunk:
                require(result['key'] not in known,'Repeated inference')
                known[result['key']] = result
    for row in targets:
        result = known[row['key']]
        row['restored'] = result['score']
        row['aux_box'] = result['box']
    print('mismatches',Counter(r['part'] for r in targets
          if r['aux'] is not None and r['aux']!=r['restored']))
    print('archive',clips.maps.seal(home/'frames.json',dict(plan=signature,rows=frames)))


if __name__=='__main__':
    os.umask(0o077)
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('root',type=Path)
    run(cli.parse_args().root.resolve())

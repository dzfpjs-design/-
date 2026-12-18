"""Compare candidate timing, not notifications, on locked camera archives."""
from collections import Counter, deque
from fractions import Fraction
from functools import lru_cache
import json
from pathlib import Path
import sys

from generic_agents.smoke_detector import _broad
from generic_agents.smoke_sequence import _box, _aligned
from scripts.fire_alert_video import checked, save
from scripts.fire_wire_compare import offsets
from scripts.fire_wire_probe import source


def profile(rows, scale, indices, stable):
    # Record all hits before any selection, cooldown or assignment. A low
    # scoring pair is never credited with a decision at the earlier frame.
    history = deque()
    result = Counter()
    first = {}
    previous = None
    for i in indices:
        row = rows[i]
        tick = row['pts']
        if type(tick) is not int or (previous is not None and tick<=previous) or scale<=0:
            raise ValueError('Invalid exposure order')
        previous = tick
        primary,secondary = row['primary'],row['secondary']
        if not all(type(v) in (float,int) and 0<=v<=1 for v in (primary,secondary)):
            raise ValueError('Missing detector score')
        box = _box(row['secondary_box'])
        if secondary>=.15 and not box:
            raise ValueError('Missing location')
        result['samples'] += 1
        if primary>=.5:
            first.setdefault('alarm',i)
        if primary>=.2 or secondary>=.5:
            first.setdefault('cue',i)
            result['cue_frames'] += 1
            # A frame is local when either triggering detector has a compact box.
            local = ((primary>=.2 and _box(row['box']) and not _broad(row['box']))
                     or (secondary>=.5 and not _broad(box)))
            if local:
                result['local_frames'] += 1
                first.setdefault('local',i)
        if 'pair' in first or primary>=.5 or not .15<=secondary<.5 or _broad(box):
            continue
        while history and (tick-history[0][1])*scale>6:
            history.popleft()
        for j,t,b in reversed(history):
            if ((tick-t)*scale>=2 and _aligned(box,b,.40) and not _aligned(box,b,.90)
                    and stable(j,i)):
                first.update(prior=j,pair=i)
                break
        history.append((i,tick,box))
    if 'pair' in first and first['pair'] < first.get('cue',len(rows)):
        result['additional_or_earlier'] = 1
    if 'cue' in first:
        # Counterfactual triage only. Keep every primary alarm, regardless
        # of its size. Never extrapolate clips or phases to camera-days.
        retained = [first[k] for k in ('local','alarm') if k in first]
        if not retained:
            result['without_wide_lost'] = 1
        elif min(retained)>first['cue']:
            result['without_wide_later'] = 1
    return dict(first=first,counts=dict(result))


def evaluate(folder, name, key, scale, records):
    import cv2
    import numpy as np
    from generic_agents.smoke_fixed_view import camera_view, same_background

    @lru_cache(80)
    def view(i):
        data = checked(folder/f'{i:06d}.jpg',records[i]['jpeg'])
        image = cv2.imdecode(np.frombuffer(data,dtype=np.uint8),cv2.IMREAD_COLOR)
        return camera_view(None,image)

    def stable(i,j):
        a,b = view(i),view(j)
        return a.pixels_sha256!=b.pixels_sha256 and same_background(a,b)

    def replay(indices):
        return profile(records,scale,indices,stable)
    phases = [replay(idx) for idx in offsets([r['pts'] for r in records],scale)]
    return dict(clip=name,source=key,phases=phases,full=replay(range(len(records))))


def run(folder, target):
    from scripts.fire_interval_replay import LOCKS
    import cv2
    cv2.setNumThreads(1)
    ledger = {}
    for file, sha in LOCKS.items():
        for name, token in json.loads(checked(folder/file,sha)).items():
            if name in ledger:
                raise ValueError('Repeated clip')
            ledger[name] = token
    expected = {f'{group}{n:02d}/{kind}' for group,k in [('pos',13),('neg',9)]
                for n in range(1,k+1) for kind in ('source','relay')}
    if set(ledger)!=expected:
        raise ValueError('Camera set changed')
    out = {}
    totals = {}
    for key,sha in sorted(ledger.items()):
        name,kind = key.split('/')
        entry,_,pts = source(folder.parent/'FIRESENSE',name)
        record = json.loads(checked(folder/key/'result.json',sha))
        rows = record['rows']
        if (record['key']!=entry['sha256'] or [r['pts'] for r in rows]!=pts
                or any(r['frame']!=i for i,r in enumerate(rows))):
            raise ValueError('Recording or timing mismatch')
        result = evaluate(folder/key,name,entry['sha256'],Fraction(entry['time_base']),rows)
        out[key] = result
        for mode, runs in [('initial',result['phases'][:1]),('phases',result['phases']),('full',[result['full']])]:
            total = totals.setdefault('/'.join((name[:3],kind,mode)),Counter())
            for run in runs:
                total.update(run['counts'])
                total.update(['runs',*run['first']])
    if len(set(r['source'] for r in out.values()))!=22:
        raise ValueError('Duplicate recording')
    print(save(target,dict(ledgers=LOCKS,clips=out,totals=totals)))


if __name__=='__main__':
    root,dest = map(Path,sys.argv[1:])
    run(root,dest)

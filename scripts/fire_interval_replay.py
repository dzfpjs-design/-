"""Retrospective 250 ms sampling study. Never load a workspace or submit an observation."""
from collections import Counter
from datetime import datetime,timedelta,timezone
from fractions import Fraction
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
import sys

import cv2
import numpy as np

from generic_agents.fire_interval import Review,confirms
from generic_agents.fire_media_clock import Capture
from generic_agents.smoke_fixed_view import camera_view,same_background
from scripts.fire_alert_video import checked,save
from scripts.fire_wire_compare import offsets
from scripts.fire_wire_probe import source

LOCKS = {
    'lock-6607a138e43c.json':'0e786b105500f3093da3a02e598ff3aa8e8f8fb7ee2a570608f32c734c4cd08f',
    'lock-6a6f57e0e29a.json':'8ece5320977918c534722899a0b8824d4140c4037adc62284c54a75880e4570e',
    'lock-f3ad335103fb.json':'8d31c7320e2ef1f009f769b5d78405a4784c9b4683e0d1b3a31d2d0b47dbcefc',
}

def simulate(folder,rows,scale):
    base = datetime(2000,1,1,tzinfo=timezone.utc)
    ledger = Counter()
    clock = [r['pts'] for r in rows]
    ticks = [round(1_000_000*Fraction(scale)*(tick-clock[0])) for tick in clock]
    scores = [dict(smoke_probability=r['primary'],box=r['box'],alarm=r['primary']>=.5) for r in rows]

    @lru_cache(128)
    def frame(i):
        raw = checked(folder/f'{i:06d}.jpg',rows[i]['jpeg'])
        return camera_view(None,cv2.imdecode(np.frombuffer(raw,np.uint8),cv2.IMREAD_COLOR))

    def same(i,j):
        a,b = frame(i),frame(j)
        return a.pixels_sha256!=b.pixels_sha256 and same_background(a,b)

    outcomes=[]
    for phase,seq in enumerate(offsets(clock,scale)):
        for partial in range(5):
            review=Review()
            main=prior=extra=False
            last=None
            cuts=[0]+list(range(partial or 5,len(seq),5))+[len(seq)]
            for left,right in zip(cuts,cuts[1:]):
                batch=Capture()
                indices=seq[left:right]
                calls=[]
                for i in indices:
                    batch.append((base+timedelta(microseconds=ticks[i]),i))
                    ordinal=i-phase+1
                    batch.media.append((ticks[i],ordinal))
                    if last is not None and ticks[i]-ticks[last]<=2_000_000:
                        skipped=list(range(max(last+1,i-3),i))
                        # Match the packet budget. The ledger has no live view
                        # lock, so it cannot claim a stable mid-stream recovery.
                        if i>last+1 and last+1 not in skipped:
                            skipped.insert(0,last+1)
                        batch.interval[ordinal]=[(base+timedelta(microseconds=ticks[j]),j,ticks[j],j-phase+1)
                                                  for j in skipped]
                        if (skipped and ticks[i]-ticks[i-1]<=250_000 and scores[i]['box']
                                and .4<=scores[i]['smoke_probability']<.5):
                            calls.append(i)
                    last=i
                results=[scores[i] for i in indices]
                plan=review.plan(batch,results,.5)
                if any(r['alarm'] for r in results):
                    main=True
                    continue
                calls=sorted(calls,key=lambda i: -rows[i]['primary'])[:2]
                ledger['prior_pairs']+=len(calls)
                if any(confirms(scores[i-1],scores[i],.5) and same(i-1,i) for i in calls):
                    prior=True
                    continue
                if plan:
                    _,side,items,trigger=plan
                    anchor=trigger.raw  # Replay batches carry original frame indices.
                    ledger['pairs']+=len(items)
                    for _,i,_,_ in items:
                        if confirms(scores[i],scores[anchor],.5):
                            if not same(i,anchor):
                                ledger['unaligned']+=1
                                continue
                            extra=True
                            ledger[side]+=1
            ledger.update(runs=1,samples=len(seq),main=int(main),prior=int(main or prior),combined=int(main or prior or extra))
            outcomes.append((phase,partial,main,prior,extra))
    return dict(counts=dict(ledger),outcomes=outcomes)


def run(folder,dest):
    cv2.setNumThreads(1)
    ledgers={}
    for name,pin in LOCKS.items():
        for key,value in json.loads(checked(folder/name,pin)).items():
            if key in ledgers:
                raise ValueError('Repeated video')
            ledgers[key]=value
    if set(ledgers)!={f'{group}{n:02d}/{kind}' for group,k in (('pos',13),('neg',9))
                      for n in range(1,k+1) for kind in ('source','relay')}:
        raise ValueError('Camera set changed')
    result={}
    totals={}
    for key,pin in sorted(ledgers.items()):
        name,kind=key.split('/')
        entry,_,pts=source(folder.parent/'FIRESENSE',name)
        data=json.loads(checked(folder/key/'result.json',pin))
        rows=data['rows']
        if (entry['sha256']!=data['key'] or [v['pts'] for v in rows]!=pts or
                any(v['frame']!=i or not 0<=v['primary']<=1 for i,v in enumerate(rows))):
            raise ValueError('Different source or frame order')
        r=simulate(folder/key,rows,entry['time_base'])
        result[key]=r
        totals.setdefault(kind+'/'+name[:3],Counter()).update(r['counts'])
        if r['counts']['main']!=r['counts']['combined'] or r['counts']['main']!=r['counts']['runs'] and name.startswith('pos'):
            print(key,r['counts'])
    for key,counts in totals.items():
        print(key,dict(counts))
    print(save(dest,dict(ledgers=LOCKS,clips=result,totals=totals,
                        policy=sha256(Path(sys.modules[Review.__module__].__file__).read_bytes()).hexdigest())))


if __name__=='__main__':
    run(Path(sys.argv[1]),Path(sys.argv[2]))

"""Require diffuse texture and persistent support before proposing a faint-smoke location.

For offline development only. This path cannot modify an existing alert or cue.
"""
from collections import deque
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context
from pathlib import Path
import sys
from time import perf_counter_ns

import cv2
import numpy as np

from scripts import fire_growth_replay as replay, fire_watch_growth as growth
from scripts.fire_cite_archive import check
from scripts.fire_occurrence_source import digest, publish, verified_json
from scripts.fire_watch_timed import OFFLINE, private

REPLAY = '2f7ea6103acfaae16ddd4ce7ea7cec3839f1a10258b9beedcdda16a1b382edeb'
RULE = dict(contrast=.05, detail=.02, change=.05, extra_support_ms=4000,
            radius=8, duplicate_window_ms=65000, area=[44,26], high_pass=13)


def diffuse(history, since, point):
    """Only compare the same support through the declared reference interval."""
    x,y = point
    brightness = []
    for t,image in history:
        if t<since:
            continue
        crop = image[y-13:y+13,x-22:x+22]
        if crop.shape!=(26,44) or not np.isfinite(crop).all():
            return 'bounds'
        if crop.std()>255*RULE['contrast']:
            return 'contrast'
        residual = image-cv2.blur(image,(13,13))
        if residual[y-13:y+13,x-22:x+22].std()>255*RULE['detail']:
            return 'texture'
        inner = image[y-6:y+7,x-6:x+7].mean()
        brightness.append(float(inner-crop.mean()))
    if len(brightness)<3 or max(brightness)-min(brightness)>255*RULE['change']:
        return 'change'
    return 'diffuse'


class Confirmation:
    def __init__(self):
        self.seen = deque()
        self.starts = {}
        self.repeated_at = None

    def apply(self, camera, result):
        if result.get('reset'):
            self.seen.clear()
            self.repeated_at = None
            self.starts.clear()
        if result.get('skipped') or not camera.history:
            return {}
        t = camera.at
        while self.seen and self.seen[0][0]<t-RULE['duplicate_window_ms']:
            self.seen.popleft()
        identity = camera.last.pixels_sha256
        if any(h==identity for _,h in self.seen):
            self.repeated_at = t
        self.seen.append((t,identity))
        # Replace all input history plus all retained motion scores before resuming.
        if self.repeated_at is not None and t-self.repeated_at<=RULE['duplicate_window_ms']:
            self.starts.clear()
            return {'repeated':True}
        out = {}
        for lane in camera.lanes:
            hit = result[lane]
            if 'box' not in hit:
                self.starts.pop(lane,None)
                continue
            x,y = hit['point']
            reason = diffuse(camera.history,hit['reference_ms'],(x,y))
            if reason!='diffuse':
                self.starts.pop(lane,None)
            else:
                t0,u,v = self.starts.get(lane,(t,x,y))
                if (x-u)**2+(y-v)**2>RULE['radius']**2:
                    t0,u,v = t,x,y
                self.starts[lane] = (t0,u,v)
                reason = 'accepted' if t-t0>=RULE['extra_support_ms'] else 'pending'
            out[lane] = reason
        return out


def sealed(folder, expected):
    index = verified_json(folder/'index.json',expected)
    plan = verified_json(folder/'plan.json',index['plan'])
    check(all(obj[k] is False for obj in (plan,index) for k in OFFLINE),'Evidence crossed boundary')
    return index,plan


def read_packet(folder,index,tag):
    packet = verified_json(folder/(tag+'.json'),index['packets'][tag])
    check(packet['plan']==index['plan'] and packet['tag']==tag and
          all(packet[k] is False for k in OFFLINE),'Mismatched clip')
    return packet['rows']


def verify(job):
    group,key,root,base,out,pin = job
    cv2.setNumThreads(1)
    tag = group+'-'+key
    path = out/(tag+'.json')
    index,_ = sealed(base,REPLAY)
    original = read_packet(base,index,tag)
    if not path.exists():
        stream = (replay.sample(root,key) if group=='video'
                  else replay.photos(root,replay.clips(root,group)[key]['frames']))
        camera,review = growth.Camera(),Confirmation()
        rows = []
        for row,(i,t,image,h) in zip(original,stream,strict=True):
            check((i,t,h)==(row['i'],row['t_ms'],row['sha']),'Changed capture')
            start = perf_counter_ns()
            decision = camera.add(tag,t,image)
            reasons = review.apply(camera,decision)
            us = (perf_counter_ns()-start)//1000
            check(decision==row['decision'],'First pass changed')
            rows.append(dict(sha=h,i=i,t_ms=t,results=reasons,compute_us=us))
        publish(path,dict(plan=pin,tag=tag,rows=rows,**OFFLINE))
    return tag,digest(path.read_bytes())


def run(inputs,base,out,pin=None):
    private(out)
    original,first = sealed(base,REPLAY)
    expected = replay.plan(inputs)
    check(first['programs']==expected['programs'] and first['policy']==expected['policy'] and
          first['sources']==expected['sources'] and
          set(original['packets'])=={g+'-'+k for g,k in expected['jobs']},'Incompatible source')
    spec = dict(first=REPLAY,rule=RULE,code=digest(Path(__file__).read_bytes()),**OFFLINE)
    publish(out/'plan.json',spec)
    actual = digest((out/'plan.json').read_bytes())
    if pin is None:
        print(actual)
        return
    check(pin==actual,'Different confirmation policy')
    jobs = [(g,k,inputs[g],base,out,pin) for g,k in expected['jobs']]
    with ProcessPoolExecutor(4,mp_context=get_context('spawn')) as pool:
        packets = {}
        for i,(tag,h) in enumerate(pool.map(verify,jobs),1):
            packets[tag]=h
            if i%5==0:
                print('verified',i,flush=True)
    publish(out/'index.json',dict(plan=pin,packets=packets,**OFFLINE))
    print('index',digest((out/'index.json').read_bytes()))


if __name__=='__main__':
    a,b,c,d,base,out,*args = sys.argv[1:]
    run(replay.directories(*map(Path,(a,b,c,d))),Path(base),Path(out),*args)

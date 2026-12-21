"""Frozen sequential evaluation of distant-smoke candidates. Never writes into a workspace."""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
from fractions import Fraction
from hashlib import sha256
import json
from multiprocessing import get_context
from pathlib import Path
import sys
from time import perf_counter_ns

import cv2
import numpy as np

from generic_agents import smoke_fixed_view
from scripts import fire_watch_growth as growth
from scripts.fire_cite_archive import check
from scripts.fire_occurrence_source import digest, publish, verified_json
from scripts.fire_watch_backfill import FRESH
from scripts.fire_watch_timed import ARCHIVE, OFFLINE, photo, private
from scripts.fire_wire_probe import MANIFEST, source

ONSETS = 'b9f11d62d24dde1c2b9c091b27d1ee479cf2e9272077e5f44c3b0a6ff450c0f9'
ORIGINS = {'midas':FRESH,'segments':ARCHIVE,'prior':ONSETS,'extra':ONSETS}
VIDEOS = ('neg02','neg04','neg07','neg08','pos02','pos04','pos10')


def clips(directory, group):
    blob = verified_json(directory/'index.json', ORIGINS[group])
    check(all(blob[k] is False for k in OFFLINE),'Unexpected evidence')
    return blob['supplemental' if group=='extra' else 'clips']


def sample(video_dir, key):
    meta,path,times = source(video_dir,key)
    check(not meta['estimated_pts'] and not meta['decoder_reported_error'] and not meta['off_cadence_steps']
          and meta['category']==key[:3] and len(times)>0,'Unexpected source clock')
    clock = Fraction(meta['time_base'])
    stream = cv2.VideoCapture(str(path))
    last = -1000
    try:
        for i,tick in enumerate(times):
            ok,image = stream.read()
            check(ok and image.shape[:2]==(meta['height'],meta['width']),'Frame mismatch')
            now = round((tick-times[0])*clock*1000)
            if now-last>=1000:
                yield i,now,image,sha256(image.tobytes()).hexdigest()
                last = now
        check(not stream.read()[0],'Missing timecode')
    finally:
        stream.release()


def photos(directory, frames):
    for f in frames:
        raw = photo(directory,f['file'],f['sha256'])
        image = cv2.imdecode(np.frombuffer(raw,dtype=np.uint8),cv2.IMREAD_COLOR|cv2.IMREAD_IGNORE_ORIENTATION)
        check(image is not None,'Missing camera pixels')
        yield f['i'],f['t_ms'],image,f['sha256']


def plan(inputs):
    jobs = []
    for name in ORIGINS:
        for key,clip in clips(inputs[name],name).items():
            check(all(f['pose']==clip['pose'] for f in clip['frames']),'Mixed poses')
            jobs.append((name,key))
    verified_json(inputs['video']/'manifest.json',MANIFEST)
    jobs.extend(('video',k) for k in VIDEOS)
    programs = [Path(__file__),Path(growth.__file__),Path(smoke_fixed_view.__file__)]
    return dict(policy=growth.POLICY,sources=dict(ORIGINS,video=MANIFEST),jobs=jobs,
                programs={p.name:digest(p.read_bytes()) for p in programs},
                opencv=cv2.__version__,numpy=np.__version__,clock='source',minimum_iou=.5,
                primary='long',contrast='short',development='midas',**OFFLINE)


def replay(job):
    group,key,root,out,pin = job
    cv2.setNumThreads(1)
    tag = group+'-'+key
    path = out/(tag+'.json')
    if not path.exists():
        stream = sample(root,key) if group=='video' else photos(root,clips(root,group)[key]['frames'])
        cam = growth.Camera()
        rows = []
        for i,t,image,h in stream:
            start = perf_counter_ns()
            decision = cam.add(tag,t,image)
            elapsed = (perf_counter_ns()-start)//1000
            rows.append(dict(i=i,t_ms=t,sha=h,decision=decision,compute_us=elapsed))
        publish(path,dict(plan=pin,tag=tag,rows=rows,**OFFLINE))
    packet = json.loads(path.read_bytes())
    check(packet['plan']==pin and packet['tag']==tag and packet['rows'],'Playback from another session')
    return tag,digest(path.read_bytes())


def directories(fresh,segments,prior,video):
    return dict(midas=fresh,segments=segments,prior=prior,extra=prior,video=video)


def run(inputs,out,pin=None):
    private(out)
    spec = plan(inputs)
    publish(out/'plan.json',spec)
    actual = digest((out/'plan.json').read_bytes())
    if pin is None:
        print(actual)
        return
    check(actual==pin,'Changed evaluation plan')
    jobs = [(g,k,inputs[g],out,pin) for g,k in spec['jobs']]
    with ProcessPoolExecutor(4,mp_context=get_context('spawn')) as pool:
        index = {}
        for i,(tag,h) in enumerate(pool.map(replay,jobs),1):
            index[tag]=h
            if i%5==0:
                print('completed',i,'of',len(jobs),flush=True)
    publish(out/'index.json',dict(plan=pin,packets=index,**OFFLINE))
    print('index',digest((out/'index.json').read_bytes()))


if __name__=='__main__':
    a,b,c,d,out,*args = sys.argv[1:]
    run(directories(*map(Path,(a,b,c,d))),Path(out),*args)

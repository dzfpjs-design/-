"""Unseen time intervals on opened development videos. No new event IDs or workspace access."""
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from io import BytesIO
import json
from multiprocessing import get_context
from pathlib import Path
import sys

import cv2
from generic_agents.fire_visibility import inspect_frames
from generic_agents.smoke_detector import _decode
from generic_agents.smoke_fixed_view import CameraView, landmarks, same_background
from scripts.fire_cite_archive import check
from scripts.fire_occurrence_source import digest, publish, verified_json
from scripts.fire_shift_match import estimate, prepare
from scripts.fire_watch_alignment import stationary
from scripts.fire_watch_clips import choose, clock, sources
from scripts.fire_watch_timed import OFFLINE, private

PAIR_RULE = 'a7c8f61aa5042b1f2aabbdac540e520b4eb13f3f54038a4bffc44c4cb166116f'


def select(item):
    frames = item['frames']
    first,thumb,delta,labels = (item[k] for k in ('first','thumb','delta','labels'))
    used,_ = choose(frames,first,thumb,delta,labels)
    prior = {i for v in used.values() for i in v['indices']}
    stamps = Counter(s[0] for _,s,_ in frames if s)
    last = None
    for i,(_,s,opened) in enumerate(frames):
        if (not s or opened or stamps[s[0]]!=1 or i in prior or
                abs(i-first)<=80+delta or abs(i-thumb)<=delta):
            last = None
            continue
        visible = all(labels.get(i-shift) for shift in range(delta+1))
        now = clock.ticks(s[0])
        pose = tuple(map(float,s[1].split('/')))
        if last:
            prev,original,prior_visible = last
            interval = (now-prev)*10
            motion = 'zoom' if pose[2]!=original[2] else 'pan' if pose!=original else 'fixed'
            if 0<interval<=2000 or (motion!='fixed' and 2000<interval<=6000):
                yield i,interval,motion,visible and prior_visible
        last = now,pose,visible


def measure(frame):
    image = frame.to_image()
    image.paste((0,0,0),(0,1054,1920,1080))
    buf = BytesIO()
    image.save(buf,format='JPEG',quality=95,subsampling=0)
    raw = buf.getvalue()
    picture = _decode(raw)
    detail = inspect_frames([{}],[(None,raw)])[0]['visibility']=='detail'
    view = CameraView(None,**landmarks(picture),details=())
    return digest(raw),detail,view,prepare(picture),cv2.cvtColor(picture,cv2.COLOR_BGR2GRAY)


def run(raw,item,calibration,edges,out,pin):
    cv2.setNumThreads(1)
    path = out/(item['name']+'.json')
    if not path.exists():
        points = {i for i,*_ in edges}
        wanted = points | {i-1 for i in points}
        reader = clock.Grid(calibration)
        results = []
        for i,f,strip in clock.stream(clock.cached_video(raw,item)):
            if i not in wanted:
                continue
            pts,stamp,old = item['frames'][i]
            check(pts==f.pts and stamp==reader.read(strip) and not old,'Wrong time or image')
            current = measure(f)
            if i in points:
                new,clear,view,terrain,grey = current
                prev,ok,prior,patch,base = previous
                detail = new!=prev and clear and ok
                same = detail and same_background(view,prior)
                terrain_ok = same and estimate(terrain,patch) is not None
                accepted = terrain_ok and stationary(base,grey)[0]
                results.append(dict(i=i,previous=prev,current=new,detail=detail,match=same,
                                    terrain=terrain_ok,accepted=accepted))
            previous = current
        check(i+1==len(item['frames']) and len(results)==len(edges),'Incomplete source')
        publish(path, dict(plan=pin,rows=results,**OFFLINE))
    packet = json.loads(path.read_bytes())
    check(packet['plan']==pin and [x['i'] for x in packet['rows']]==[e[0] for e in edges],
          'Different selection')
    return item['name'],digest(path.read_bytes())


def report(plan,out,files):
    counts = defaultdict(Counter)
    for key,sha in files.items():
        edges = plan['sources'][key]['edges']
        results = verified_json(out/(key+'.json'),sha)['rows']
        for (_,dt,motion,visible),row in zip(edges,results,strict=True):
            bucket = motion if dt<=2000 else 'long-'+motion
            for group in ([bucket,'visible-'+bucket] if visible else [bucket]):
                values = counts[group]
                values['pairs'] += 1
                for name in ('detail','match','terrain','accepted'):
                    values[name] += int(row[name])
                if row['accepted']:
                    values['ms'] += dt
    return counts


def main(raw,clocks,out):
    import av,numpy,PIL
    private(out)
    items,versions = sources(raw,clocks)
    check(versions==[av.__version__,PIL.__version__,numpy.__version__],'Decoder changed')
    items = [v for v in items if v['name']!='project07']
    programs = [Path(__file__)] + [Path(__file__).with_name(x+'.py') for x in
                                ('fire_watch_alignment','fire_shift_match','fire_watch_clips','fire_projectx_clock')]
    programs.extend(Path(__file__).resolve().parents[1]/'src/generic_agents'/(x+'.py') for x in
                    ('smoke_fixed_view','fire_visibility','smoke_detector'))
    pins = {p.name:digest(p.read_bytes()) for p in programs}
    check(len(items)==9 and pins['fire_watch_alignment.py']==PAIR_RULE,'Wrong development cohort or rule')
    selected = {x['name']:dict(raw=x['raw'],xml=x['xml'],clock=x['clock'],edges=list(select(x)))
                for x in items}
    plan = dict(sources=selected,versions=versions,cv=cv2.__version__,programs=pins,**OFFLINE)
    publish(out/'selection.json',plan)
    pin = digest((out/'selection.json').read_bytes())
    calibration = next(clock.stream(clock.cached_video(raw,items[0])))[2]
    with ProcessPoolExecutor(3,mp_context=get_context('spawn')) as pool:
        jobs = [pool.submit(run,raw,x,calibration,selected[x['name']]['edges'],out,pin) for x in items]
        files = dict(job.result() for job in jobs)
    summary = report(plan,out,files)
    publish(out/'summary.json',dict(plan=pin,files=files,summary=summary,**OFFLINE))
    print(json.dumps(summary,sort_keys=True))


if __name__=='__main__':
    main(*map(Path,sys.argv[1:]))

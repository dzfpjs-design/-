"""Replay original, pinned video and media timestamps through the local inference worker."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from io import BytesIO
import os
from pathlib import Path
import sys

import cv2
from PIL import Image

from generic_agents import fire_area_guard, fire_backdrop, fire_inference_worker as worker, fire_temporal, fire_view_return
from generic_agents.fire_media_clock import Capture, Timeline
from scripts.fire_bench import PRIMARY, SECONDARY
from scripts.fire_feature_maps import checked, seal
from scripts.fire_onset import read, require, fingerprint
from scripts.fire_timed_review import sample_times

DIRECTORY = '背景变化'
TRIAL = '固定机位近景-1218'
INPUTS = '6f8894ff3e200848bc1a0883dffc09534af80703a535697fbb8d398e512c6a96'
INDEPENDENT = '54d0ae92b6c6a85e467456aa9a644c1f7bba9ef1f45de85fa71b667a0a916a3f'


def clips(root):
    near = root/TRIAL
    for r in read(near/'inputs.json', INPUTS):
        yield dict(name=r['id'], path=near/r['file'], sha=r['sha256'],
                   ticks=read(near/r['pts_us'],r['pts_digest']), unit='1/1000000', interval=(0,60))
    folder = root/DIRECTORY/'独立抽查'
    for r in read(folder/'holdout.json', INDEPENDENT):
        yield dict(name=Path(r['file']).stem, path=root/r['file'], sha=r['sha256'],
                   ticks=read(folder/r['pts_file'], r['pts_sha256']), unit=r['time_base'],
                   interval=(r['valid']['start_s'],r['valid']['end_s']))


def frames(clip):
    start, end = clip['interval']
    times = {i:t for i,t in sample_times(clip['ticks'],clip['unit']) if start <= t <= end}
    reader = cv2.VideoCapture(str(clip['path']))
    try:
        for i in range(len(clip['ticks'])):
            ok, bgr = reader.read()
            require(ok,'Truncated video')
            if i not in times:
                continue
            image = Image.fromarray(cv2.cvtColor(bgr,cv2.COLOR_BGR2RGB))
            image.thumbnail((1280,720))
            stream = BytesIO()
            image.save(stream,format='JPEG',quality=72,optimize=False)
            yield i,times[i],stream.getvalue()
        require(not reader.read()[0], 'Extra frames in video')
    finally:
        reader.release()


def process(root, pin, clip, output):
    checked(clip['path'],clip['sha'])
    dest = output/pin/(clip['sha']+'.json')
    if dest.exists():
        lock = read(dest)
        require(lock['plan']==pin and lock['source']==clip['sha'] and lock['data'], 'Unexpected checkpoint')
        return lock
    config = {k:os.environ[k] for k in ('GA_SMOKE_PRIMARY_ONNX','GA_SMOKE_SECONDARY_ONNX')}
    config.update(GA_SMOKE_PROVIDER='cpu',GA_SMOKE_PRIMARY_SHA256=PRIMARY,GA_SMOKE_SECONDARY_SHA256=SECONDARY)
    window = dict(segment=clip['sha'],batch=0)
    context = dict(scope_id=pin,source_id=clip['sha'],view_id='fixed',threshold=.5,_segment=window)
    data, timeline = [], Timeline()

    def submit(batch):
        window['batch'] += 1
        timeline.before(batch, window)
        rows = worker.analyze(sys.executable,config,batch,context)
        window['history'] = rows[-1].pop('_next_window',{})
        timeline.after(batch,rows,window)
        for (_,raw),(pts,n),row in zip(batch,batch.media,rows,strict=True):
            require(not row.get('comparison_failed') and row['secondary_score'] is not None and
                    row['alarm']==(row['smoke_probability']>=.5),'Incomplete analysis')
            data.append(dict(frame=n-1,at=pts/1e6,sha=fingerprint(raw),visibility=row['visibility'],
                             alarm=row['alarm'],follow=row['follow_up'],changed=row.get('view_changed',False),
                             check=row.get('view_check'),stable=row.get('view_stable',False),
                             review=bool(row.get('temporal_review'))))

    batch = Capture()
    for i,sec,photo in frames(clip):
        batch.append((datetime(2020,1,1,tzinfo=timezone.utc)+timedelta(seconds=sec),photo))
        batch.media.append((round(sec*1e6),i+1))
        if len(batch)==5:
            submit(batch)
            batch=Capture()
    if batch:
        submit(batch)
    require(data and not any(timeline.data[k] for k in ('missing','gaps','resets')), 'Media time discontinuity')
    if clip['name'] in ('vehicle','grass'):
        ref = root/TRIAL/'现用值守复测'/(clip['sha']+'.json')
        original = read(ref,ref.with_suffix('.sha').read_text())['rows']
        for before,after in zip(original,data,strict=True):
            require(all(before[k]==after[k] for k in ('frame','at','sha','alarm','follow','visibility')),
                    'Frame or detector decision changed')
    item=dict(plan=pin,source=clip['sha'],data=data)
    seal(dest,item)
    return item


def run(root, output=None):
    from generic_agents import fire_fixed_edges, fire_visibility, smoke_fixed_view, smoke_detector
    output = output or root/DIRECTORY
    archive = list(clips(root))
    require(len({s['sha'] for s in archive})==len(archive)==12,'Missing or repeated clip')
    pin=seal(output/'plan.json',dict(inputs=[INPUTS,INDEPENDENT],models=[PRIMARY,SECONDARY],
        features=[fingerprint(Path(m.__file__).read_bytes()) for m in
                  (fire_fixed_edges, fire_visibility, smoke_fixed_view, smoke_detector)],
        code=[fingerprint(Path(p).read_bytes()) for p in
              (__file__,fire_backdrop.__file__,fire_temporal.__file__,worker.__file__,
               fire_view_return.__file__,fire_area_guard.__file__)]))
    print(pin,flush=True)
    seen={}
    try:
        with ThreadPoolExecutor(3) as pool:
            for clip,item in zip(archive,pool.map(lambda c:process(root,pin,c,output),archive),strict=True):
                rows=item['data']
                changed=[s['at'] for s in rows if s['changed']]
                seen[clip['name']]=fingerprint((output/pin/(clip['sha']+'.json')).read_bytes())
                print(clip['name'],len(rows),len(changed),changed[:1],changed[-1:],
                      sum(s['alarm'] and s['changed'] for s in rows),flush=True)
    finally:
        worker.close_workers()
    return seal(output/'results.json',dict(plan=pin,files=seen))


if __name__=='__main__':
    os.umask(0o077)
    cv2.setNumThreads(1)
    parser = argparse.ArgumentParser()
    parser.add_argument('root', type=Path)
    parser.add_argument('--output', type=Path, help='Fresh or resumable checkpoint directory for this revision')
    args = parser.parse_args()
    print(run(args.root.resolve(),args.output))

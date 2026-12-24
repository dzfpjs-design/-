"""Wall-clock evaluation on frozen local development clips. No devices or live DB.

Each lane reads one chronological camera. Only the relative device times are
replayed. The synthetic epoch cannot be used for field attribution.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
import json
import os
from pathlib import Path
import sys
from threading import BoundedSemaphore
import time

from generic_agents import fire_inference_worker as worker, fire_rapid_review as rapid
from generic_agents.fire_watch_focus import compact, location, review_cue
from generic_agents.smoke_sequence import _aligned
from scripts.fire_cite_archive import check
from scripts.fire_occurrence_source import digest, publish, verified_json

ARCHIVE = '7ab01ed788b0fde370b9457fd6d5961d71f1d0239ad0ceb0e0018f6d5e6182b2'
POLICY = dict(reader_limit=4, active_and_queued=2, primary=.5, secondary=.5,
              weak=.2, clock='relative', playback=1, gap_ms=2000, one_picture_per_read=True,
              require_agreement=.5, advisory_only=True)
OFFLINE = dict(training=False, acceptance=False, field_evidence=False)
EPOCH = datetime(2000,1,1,tzinfo=timezone.utc)


def private(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    check(path.resolve() == path.absolute() and not path.stat().st_mode & 0o077,
          'Private output directory required')


def local_models():
    config = json.loads((Path.home()/'.config/generic-agents/smoke-runtime.json').read_bytes())
    pins = tuple(config['GA_SMOKE_'+s+'_SHA256'] for s in ('PRIMARY','SECONDARY'))
    check(pins == rapid.PINS,'Unexpected local model revisions')
    args = {k:config[k] for k in ('GA_SMOKE_PRIMARY_ONNX','GA_SMOKE_SECONDARY_ONNX',
                                 'GA_SMOKE_PRIMARY_SHA256','GA_SMOKE_SECONDARY_SHA256')}
    args['GA_SMOKE_PROVIDER'] = 'cpu'
    return config['GA_SMOKE_PYTHON'],args


def photo(root, name, fingerprint):
    path = root/name
    check(path.resolve()==path.absolute() and path.resolve().is_relative_to(root.resolve())
          and 0<path.stat().st_size<=1024*1024, 'Outside image limits')
    raw = path.read_bytes()
    check(digest(raw)==fingerprint, 'Camera original changed')
    return raw


def schedule(clips):
    if set(clips)=={'new00-onset'}:
        return [['new00-onset']]
    names = [f'project{i:02d}-{k}' for k in ('label','unknown') for i in range(10)]
    check(set(clips)==set(names),'Missing same-camera segment')
    waves = [names[i:i+4] for i in range(0,len(names),4)]
    for wave in waves:
        check(len({clips[k]['source'] for k in wave})==len(wave),'Duplicate camera in parallel group')
    return waves


def validate(root, clips):
    for clip in clips.values():
        check(clip['frames'] and 0<=clip['delta']<=7, 'Missing clip')
        previous = start = None
        for frame in clip['frames']:
            stamp = datetime.fromisoformat(frame['stamp'])
            if start is None:
                start = stamp
            gap = None if previous is None else round((stamp-previous).total_seconds()*1000)
            check(frame['t_ms']==round((stamp-start).total_seconds()*1000)
                  and gap == frame['gap_ms'] and (gap is None or 0 < gap <= 6000)
                  and frame['reset']==(gap is None or gap>2000)
                  and frame['pose']==clip['pose'] and len(frame['labels'])==clip['delta']+1,
                  'Unusable clock or pose')
            photo(root,frame['file'],frame['sha256'])
            previous = stamp


def preparation(root, out, source):
    private(out)
    data = verified_json(root/'index.json',source)
    check(all(data[k] is False for k in OFFLINE),'Unexpected evidence category')
    clips = data['clips']
    waves = schedule(clips)
    validate(root,clips)
    programs = [Path(__file__), *(Path(worker.__file__).with_name(s+'.py') for s in
                ('fire_rapid_review','fire_inference_worker','fire_temporal','fire_backdrop',
                 'fire_fixed_edges','fire_view_return','fire_area_guard','fire_visibility','fire_watch_focus',
                 'smoke_sequence','smoke_detector',
                 'smoke_fixed_view','smoke_triage','fire_compute'))]
    plan = dict(source=source, rule=POLICY, weights=[*rapid.PINS,rapid.WEIGHT], revision=rapid.REVISION,
                waves=waves, code={p.name:digest(p.read_bytes()) for p in programs}, **OFFLINE)
    publish(out/'plan.json',plan)
    return clips, waves, digest((out/'plan.json').read_bytes())


def qualifies(r):
    return (not r['follow_up'] and not r['alarm'] and not r.get('temporal_review')
            and (r['smoke_probability']>=.2 or r['secondary_score']>=.5))


def screen(r, proposed):
    """Frame-level policy only. A displayed cue still needs an authorized saved hint."""
    if not qualifies(r) or r['category']!='weak':
        return 'not_weak'
    if (r.get('visibility')!='detail' or r.get('signal_missing') or r.get('view_changed')
            or r.get('comparison_failed') or r.get('observation_issue') not in (None,'single_frame')):
        return 'quality'
    if location(r,.5) or review_cue(dict(r,threshold=.5)):
        return 'already_located'
    if not compact(proposed):
        return 'no_small_box'
    for field,score,cut in (('box','smoke_probability',.2),('secondary_box','secondary_score',.5)):
        weak = compact(r.get(field))
        if r[score]>=cut and weak and _aligned(weak,proposed,.5):
            return 'agreed'
    return 'different_location'


class Queue:
    """One CPU specialist plus one waiting ticket. A ticket contains no image bytes."""
    def __init__(self, pool, model, root):
        self.pool, self.model, self.root = pool,model,root
        self.slots = BoundedSemaphore(POLICY['active_and_queued'])

    def offer(self, name, fingerprint, origin):
        if not self.slots.acquire(blocking=False):
            return None
        try:
            future = self.pool.submit(self.run, name, fingerprint, origin, time.monotonic_ns())
            # A cancelled queued job never reaches run's finally block.
            future.add_done_callback(self._cancelled)
            return future
        except BaseException:
            self.slots.release()
            raise

    def _cancelled(self, future):
        if future.cancelled():
            self.slots.release()

    def run(self, name, fingerprint, origin, offered):
        try:
            start = time.monotonic_ns()
            raw = photo(self.root,name,fingerprint)
            try:
                box = self.model(raw)
                state = 'located' if box else 'empty'
            except (OSError,RuntimeError,EOFError,ValueError):
                box,state = None,'unavailable'
            finish = time.monotonic_ns()
            return dict(state=state, box=box, wait_ms=(start-offered)/1e6, run_ms=(finish-start)/1e6,
                        total_ms=(finish-origin)/1e6)
        finally:
            self.slots.release()


def stream(key, shots, root, python, config, queue, origin):
    history, rows, pending = {},[],[]
    for i,(name,fingerprint,t,reset) in enumerate(shots):
        due = origin + t*1_000_000
        delay = (due-time.monotonic_ns())/1e9
        if delay>0:
            time.sleep(delay)
        start = time.monotonic_ns()
        raw = photo(root,name,fingerprint)
        if reset:
            history = {}
        ctx = dict(scope_id='development',source_id=key,view_id=key,threshold=.5,
                   _segment=dict(segment=key,batch=i,history=history))
        row, = worker.analyze(python,config,[(EPOCH+timedelta(milliseconds=t),raw)],ctx)
        main_finished = time.monotonic_ns()
        check(row.get('secondary_score') is not None and not row.get('comparison_failed')
              and row['alarm']==(row['smoke_probability']>=.5), 'Inconsistent primary result')
        history = row.pop('_next_window')
        output = dict(sha=fingerprint,t_ms=t,start_ms=(start-due)/1e6,
                      main_ms=(main_finished-start)/1e6,latency_ms=(main_finished-due)/1e6,
                      result=row,review=dict(state='not_requested',box=None))
        rows.append(output)
        if qualifies(row):
            future = queue.offer(name,fingerprint,due)
            if future is None:
                output['review']['state']='saturated'
            else:
                pending.append((output,future))
    # Only join supplemental futures when this camera has no more images to process.
    for output, future in pending:
        output['review']=future.result()
    return rows


def run(root, out, source, expected):
    clips, waves, pin = preparation(root,out,source)
    check(pin==expected,'Different sampling plan')
    py, config = local_models()
    index = {}
    for n,keys in enumerate(waves):
        tag = f'wave-{n}'
        path, marker = out/(tag+'.json'),out/(tag+'.sha256')
        if not marker.exists():
            check(not path.exists(),'Unsealed wave; inspect before continuing')
            with rapid.RapidReview(py,os.environ['GA_RAPID_WEIGHT']) as model:
                try:
                    with ThreadPoolExecutor(1) as supplemental, ThreadPoolExecutor(4) as readers:
                        queue = Queue(supplemental,model,root)
                        origin = time.monotonic_ns()+300_000_000
                        jobs = {}
                        for key in keys:
                            inputs = [(f['file'],f['sha256'],f['t_ms'],f['reset']) for f in clips[key]['frames']]
                            jobs[key] = readers.submit(stream,key,inputs,root,py,config,queue,origin)
                        outputs = {k:v.result() for k,v in jobs.items()}
                finally:
                    worker.close_workers()
                stats = model.snapshot()
            publish(path,dict(plan=pin,wave=n,outputs=outputs,model=stats,**OFFLINE))
            publish(marker,digest(path.read_bytes()))
        h = json.loads(marker.read_bytes())
        packet = verified_json(path,h)
        check(packet['plan']==pin and packet['wave']==n and sorted(packet['outputs'])==sorted(keys),
              'Mismatched group')
        index[tag]=h
        print('wave',n+1,'of',len(waves),'frames',sum(map(len,packet['outputs'].values())),
              'model',packet['model'],flush=True)
    publish(out/'index.json',dict(waves=index,plan=pin,**OFFLINE))
    print('index',digest((out/'index.json').read_bytes()))


def main(root, out, source, *args):
    if not args:
        print(preparation(root,out,source)[2])
    elif len(args)==1:
        run(root,out,source,args[0])
    else:
        raise ValueError('Expected plan digest')


if __name__=='__main__':
    main(Path(sys.argv[1]),Path(sys.argv[2]),ARCHIVE,*sys.argv[3:])

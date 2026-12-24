"""Offline fixed-view checks on opened clips only. No workspace or elapsed uptime claims."""
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timedelta, timezone
import json
from multiprocessing import get_context
import os
from pathlib import Path
import sys

import cv2
from generic_agents import fire_watch_coverage as coverage
from generic_agents.fire_compute import load_detector
from generic_agents.fire_inference_worker import _score
from scripts import fire_growth_replay as replay, fire_shift_controls as controls
from scripts.fire_cite_archive import check
from scripts.fire_occurrence_source import digest, publish
from scripts.fire_watch_timed import OFFLINE, photo, private


def controls_for(root):
    index = controls.checked(root/'index.json', controls.CLOCK)
    check(len(index['clocks']) == 10 and not index['field_evidence'] and not index['acceptance'],
          'Unexpected camera set')
    for n, (folder, pin) in enumerate(sorted(index['clocks'].items())):
        base = root/folder
        raw = controls.checked(base/'clock.json',pin)['frames']
        rows = [(i,r,sha) for i,(_,r,sha) in enumerate(raw) if sha]
        check(len(rows) == 161 and rows[-1][0]-rows[0][0] == 160, 'Unexpected clip')
        key = f'project{n:02d}'
        edges = {j:(kind, gap*10) for mode,kind,_,_,_,_,j,gap in
                 controls.project_pairs(key, rows, Counter()) if mode == 'adjacent'}
        yield key, base, [(i,sha,*edges.get(i,(None,None))) for i,_,sha in rows]


def samples(job):
    group, key, base, control = job
    if group == 'ptz':
        t = 0
        for i,sha,kind,gap in control:
            frame = base/f'{i}.jpg'
            check(frame.resolve()==frame.absolute(), 'Unexpected path')
            raw = frame.read_bytes()
            check(digest(raw)==sha, 'Unverified frame')
            # Only elapsed time in a verified contiguous run has meaning.
            t = 0 if gap is None else t+gap
            yield i,t,raw,kind
    elif group == 'video':
        for i,t,image,_ in replay.sample(base,key):
            ok,encoded = cv2.imencode('.jpg', image, [cv2.IMWRITE_JPEG_QUALITY,95])
            check(ok, 'Encoding failed')
            yield i,t,encoded.tobytes(),'video' if t else None
    else:
        for n,f in enumerate(replay.clips(base,group)[key]['frames']):
            yield f['i'],f['t_ms'],photo(base,f['file'],f['sha256']), 'clip' if n else None


def setup():
    global detector
    detector = load_detector('cpu')


def run(job, out, pin):
    tag = job[0]+'-'+job[1]
    target = out/(tag+'.json')
    if not target.exists():
        rows = []
        epoch = datetime(2000,1,1,tzinfo=timezone.utc)
        for i,t,raw,kind in samples(job):
            gap = t-rows[-1]['ms'] if kind else None
            check(gap is None or gap>0, 'Non-monotone clock')
            if gap is None or gap>2000:
                window = dict(segment=tag+'-'+str(i), batch=0)
            window['batch'] += 1
            context = dict(scope_id='offline',source_id=tag,view_id='fixed',threshold=.5,_segment=window)
            result, = _score(detector,[(epoch+timedelta(milliseconds=t), raw)],context)
            check(not result.get('comparison_failed') and result['secondary_score'] is not None,
                  'Incomplete inference')
            window['history'] = json.loads(json.dumps(result.pop('_next_window')))
            old_clear = (result['visibility']=='detail' and not result.get('view_changed')
                         and not result.get('signal_missing') and result.get('view_stable') is not False
                         and result.get('observation_issue') not in ('stale','frozen','auxiliary_unavailable'))
            rows.append(dict(i=i,ms=t,gap=gap,edge=kind,sha=digest(raw),alarm=result['alarm'],
                             score=result['smoke_probability'],secondary=result['secondary_score'],
                             previous=old_clear, clear=coverage._state(result)==coverage._CLEAR,
                             check=result.get('view_check'), changed=bool(result.get('view_changed')),
                             visibility=result['visibility'], issue=result.get('observation_issue')))
        publish(target, dict(plan=pin,tag=tag,rows=rows,**OFFLINE))
    body = target.read_bytes()
    packet = json.loads(body)
    check(packet['plan']==pin and packet['tag']==tag and packet['rows'], 'Wrong checkpoint')
    return tag,digest(body)


def totals(out, files):
    summary = {'clips':Counter(), 'ptz':Counter(), 'supplemental':Counter(), 'edges':{}}
    unique = set()
    for tag,sha in sorted(files.items()):
        items = replay.verified_json(out/(tag+'.json'),sha)['rows']
        # The alternative timestamp tie-break reuses photos from the main
        # analysis. It must not increase the apparent independent sample size.
        extra = tag.startswith('extra-')
        group = summary['supplemental' if extra else 'ptz' if tag.startswith('ptz-') else 'clips']
        group['sequences'] += 1
        last = None
        for row in items:
            unique.add(row['sha'])
            group['frames'] += 1
            for name in ('alarm','previous','clear','changed'):
                group[name] += int(row[name])
            if row['check']:
                group[row['check']] += 1
            group['withheld'] += int(row['previous'] and not row['clear'])
            group['alarm_on_withheld'] += int(row['alarm'] and row['previous'] and not row['clear'])
            check(not row['clear'] or row['previous'], 'Unexpected coverage increase')
            if row['gap'] is not None:
                bucket = ('extra' if extra else row['edge'])+('-short' if row['gap']<=2000 else '-gap')
                counts = summary['edges'].setdefault(bucket, Counter())
                counts['pairs'] += 1
                for name in ('previous','clear'):
                    if last[name] and row[name] and row['gap']<=2000 and last['sha']!=row['sha']:
                        counts[name] += 1
                        counts[name+'_ms'] += row['gap']
            last = row
    return dict(summary,distinct_images=len(unique))


def main(fresh,segments,prior,video,clock,out):
    private(out)
    inputs = replay.directories(fresh,segments,prior,video)
    original = replay.plan(inputs)
    jobs = [(group,key,inputs[group],None) for group,key in original['jobs']]
    jobs += [('ptz',*job) for job in controls_for(clock)]
    files = [Path(__file__),Path(controls.__file__),Path(replay.__file__)]
    files.extend(Path(coverage.__file__).with_name(name+'.py') for name in (
        'fire_backdrop','fire_fixed_edges','fire_view_return','fire_area_guard','fire_temporal','fire_compute',
        'fire_inference_worker','smoke_detector',
        'fire_watch_coverage','smoke_fixed_view','fire_visibility','smoke_sequence'))
    models = [os.environ['GA_SMOKE_'+which+'_SHA256'] for which in ('PRIMARY','SECONDARY')]
    publish(out/'plan.json',dict(programs={p.name:digest(p.read_bytes()) for p in files},
            sources=original['sources'],clock=controls.CLOCK,models=models,threshold=.5,
            opencv=cv2.__version__,jobs=[job[:2] for job in jobs],**OFFLINE))
    pin = digest((out/'plan.json').read_bytes())
    with ProcessPoolExecutor(5,mp_context=get_context('spawn'),initializer=setup) as pool:
        results = [pool.submit(run,job,out,pin) for job in jobs]
        files = dict(f.result() for f in results)
    check(len(files)==len(jobs), 'Missing clip')
    report = totals(out,files)
    publish(out/'report.json', dict(plan=pin,files=files,summary=report,**OFFLINE))
    print(json.dumps(report, sort_keys=True))


if __name__ == '__main__':
    main(*map(Path,sys.argv[1:]))

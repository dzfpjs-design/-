"""Replay public, already opened FIRESENSE material without changing a detector score."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import timedelta
from fractions import Fraction
from hashlib import sha256
import json
from itertools import islice
from math import ceil
import os
from pathlib import Path
import time
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import industry_video_worker as video
from generic_agents.config import settings
from generic_agents.db import engine
from generic_agents.evidence import evidence_bytes
from generic_agents.fire_media_clock import Capture
from generic_agents.industry_automation import IndustryAlarm
from generic_agents.industry_camera_reports import _ACTION
from generic_agents.industry_video import IndustryVideoWatch as Watch
from generic_agents.industry_worker import process_workspace
from generic_agents.models import Audit, Observation
from generic_agents.worker import process_once
from scripts.fire_wire_probe import checked, source
from tests.fire_wire_trace import LOCKS
from tests.test_fire_continuous_watch import start
from tests.test_fire_dispatch_browser import isolated
from tests.test_fire_gateway_burst import devices
from tests.test_fire_parallel_review import fail
from tests.test_fire_rtsp_duty import connect, gateway
from tests.test_industry_video import _station
from tests.test_setup_trial import _ok


def material(name, *, original=False):
    entry, _, clock = source((Path(os.environ['GA_FIRE_TEMPORAL'])/'FIRESENSE').resolve(), name)
    folder = Path(os.environ['GA_WIRE_ORIGINAL'])
    locks = {k:v for f, h in LOCKS.items() for k,v in json.loads(checked(folder/f,h)).items()}
    sub = name+('/source' if original else '/relay')
    archive = json.loads(checked(folder/sub/'result.json', locks[sub]))
    assert archive['key'] == entry['sha256']
    rows = archive['rows']
    assert [r['pts'] for r in rows] == clock
    if not original:  # Only the relay needs an unambiguous reverse index of every image.
        assert len(rows) == len(clock) == len({r['jpeg'] for r in rows})
    unit = Fraction(entry['time_base'])
    assert [at-clock[0] for at in clock] == list(range(len(rows)))
    return folder/sub, rows, unit


def samples(name, loops):
    root, rows, unit = material(name)
    step = ceil(Fraction(1,4)/unit)
    frames = []
    for i in range(0, len(rows)*loops, step):
        n = i % len(rows)
        data = (root/f'{n:06d}.jpg').read_bytes()
        assert rows[n]['jpeg'] == sha256(data).hexdigest()
        frames.append((i+1, round((i+1)*unit*1000000), data))
    assert frames[-1][1] < 59_000_000
    return frames, len(rows)


def saved(wid, original, length, *, source_id=None, positions=None):
    with Session(engine()) as db:
        records = []
        tasks = {}
        for a in db.scalars(select(IndustryAlarm).filter_by(workspace_id=wid).order_by(IndustryAlarm.created_at)):
            signal = db.get(Observation, a.signal_id)
            if source_id is not None and signal.source_id != source_id:
                continue
            proof = db.scalars(select(Audit).filter_by(workspace_id=wid, object_id=a.signal_id,
                                                        action='industry.video.frame')).one().data
            event = db.scalars(select(Audit).filter_by(workspace_id=wid, object_id=a.task_id).where(
                Audit.action.in_(['industry.alert.created', 'industry.alert.linked']),
                Audit.data['signal_id'].as_string()==a.signal_id)).one()
            n = proof['media_clock']['ordinal']
            receipt = db.scalars(select(Audit).filter_by(workspace_id=wid, object_id=a.signal_id,
                                                         action=_ACTION)).one().data
            _, photo = evidence_bytes(db, SimpleNamespace(workspace_id=wid), receipt['image'])
            assert photo == original[n] and receipt['sha'] == sha256(photo).hexdigest()
            assert signal.status == 'processed'
            created = event.action == 'industry.alert.created'
            assert created == (a.task_id not in tasks)
            tasks.setdefault(a.task_id, len(tasks)+1)
            idx = positions[n] if positions is not None else n-1
            records.append(dict(frame=idx%length, cycle=idx//length, ordinal=n, task=tasks[a.task_id],
                                new=created, reason=event.data.get('association'), box=proof.get('box'),
                                changed=bool(proof.get('view_changed')), uncertain=bool(proof.get('view_unverified')),
                                category=proof.get('category')))
    return records, list(tasks)


@pytest.mark.skipif(not os.getenv("GA_FIRE_REPEAT_OUTPUT"), reason="Requires local videos and isolated database")
@pytest.mark.parametrize("name,loops", [('pos02',1), ('pos13',1), ('pos13',3), ('neg01',1), ('neg06',1), ('neg07',1)])
def test_repeated_views(client, account, monkeypatch, name, loops):
    isolated()
    frames, length = samples(name, loops)
    original = {n:data for n, _, data in frames}
    for live in _station(client, account):
        wid, current, _ = start(client, live)
        url = live[1]
        scored = []
        post = video._post

        def observe(db, principal, watch, grant, app, batch, values, *args, **kwargs):
            post(db, principal, watch, grant, app, batch, values, *args, **kwargs)
            for (_, n), value in zip(batch.media, values, strict=True):
                scored.append(dict(ordinal=n, frame=(n-1)%length, cycle=(n-1)//length,
                                   batch=kwargs['sequence'], alarm=value['alarm'],
                                   score=value['smoke_probability'], category=value['category'],
                                   view=value.get('view_check'), changed=value.get('view_changed',False),
                                   corroborated=bool(value.get('view_corroborated')),
                                   stable=value.get('view_stable',False), box=value.get('box')))

        def replay(gateway, channel, deadline, permit, submit, **kwargs):
            base, started = permit.stamp(), time.monotonic()
            for i in range(0,len(frames),5):
                chunk = Capture()
                for n, pts, data in frames[i:i+5]:
                    when = base + timedelta(microseconds=pts)
                    chunk.append((when,data))
                    chunk.media.append((pts,n))
                    chunk.deliveries.append(when)
                time.sleep(max(0, started + pts/1000000 - time.monotonic()))
                permit()
                submit(chunk)
                while process_once(workspace_id=wid,kinds=['process_observation'],deliver=False):
                    process_workspace(wid)

        monkeypatch.setattr(video, 'read_segment', replay)
        monkeypatch.setattr(video, '_post', observe)
        monkeypatch.setattr(video, '_blocked', fail)
        assert video.watch_once(wid)
        engine().dispose()
        assert [r['ordinal'] for r in scored] == list(original)
        records, tasks = saved(wid, original, length)
        result = dict(name=name, repeats=loops, frames=length, samples=scored, records=records,
                      evidence=False, acceptance=False, deployed=False)
        path = Path(os.environ["GA_FIRE_REPEAT_OUTPUT"])/f"{name}-{loops}.json"
        with path.open("x") as stream:
            json.dump(result, stream, allow_nan=False)
        assert not current()['issue']
        assert _ok(client.get(url+'/alerts'))['total'] == len(tasks)
        _, rows, _ = material(name)
        assert all(abs(r['score'] - rows[r['frame']]['primary']) < 1e-5 for r in scored)
        expected = {('pos02',1):[(32,0),(712,0),(1472,0)],
                    ('pos13',1):[(8,0)], ('pos13',3):[(8,0),(1,1)]}
        assert [(r['frame'],r['cycle']) for r in records] == expected.get((name,loops), [])
        if name == 'pos02':
            assert len(tasks) == 3 and all(r['reason']=='changed_view' for r in records[1:])
            assert [r['frame'] for r in scored if r['corroborated']] == [640,656]
            assert sum(r['alarm'] for r in scored) == 190


@pytest.mark.skipif(not os.getenv('GA_FIRE_REPEAT_WIRE'), reason='Requires isolated FIRESENSE relay')
@pytest.mark.parametrize("repeat", [False, True])
def test_camera_restarts_and_end_of_file(client, account, monkeypatch, tmp_path, repeat):
    """Do not discard the last partial batch when the single-pass publisher stops."""
    isolated()
    names = ('pos02', 'pos13', 'neg07')
    root = (Path(os.environ['GA_FIRE_TEMPORAL'])/'FIRESENSE').resolve()
    movies = [source(root, name)[1] for name in names]
    refs = {name:material(name)[:2] for name in names}
    clocks = {name:{r['jpeg']:i for i,r in enumerate(rows)} for name,(_,rows) in refs.items()}
    captured = {name:[] for name in names}
    original_post = video._post

    def trace(db, principal, watch, grant, app, batch, values, *args, **kwargs):
        original_post(db, principal, watch, grant, app, batch, values, *args, **kwargs)
        name = by_channel[watch.channel_id]
        for i, ((stamp, photo), (pts, number), result) in enumerate(zip(batch, batch.media, values, strict=True)):
            frame = clocks[name][sha256(photo).hexdigest()]
            captured[name].append(dict(frame=frame, ordinal=number, batch=kwargs['sequence'],
                pts=pts, decode_us=round((stamp-batch[0][0]).total_seconds()*1000000),
                received_us=round((batch.deliveries[i]-batch[0][0]).total_seconds()*1000000)
                    if batch.deliveries else None,
                issue=result.get('observation_issue'), visibility=result.get('visibility'),
                secondary=result.get('secondary_score'), checked=bool(result.get('comparison_failed')),
                view=result.get('view_check'), stable=result.get('view_stable', False),
                corroborated=bool(result.get('view_corroborated')),
                changed=result.get('view_changed', False), category=result['category'],
                score=result['smoke_probability'], alarm=result['alarm'], box=result.get('box')))

    monkeypatch.setattr(video, "_post", trace)
    for live in _station(client, account):
        wid, url, _, change, _ = live
        _ok(change('stop'))
        inputs = dict(islice(devices(client, url), len(names)))
        with ExitStack() as stack:
            api, rtsp, paths, pubs = gateway(stack, movies, tmp_path, encoded=True, repeat=repeat)
            monkeypatch.setenv('GA_MEDIA_ALLOWED_ORIGINS',api+','+rtsp)
            monkeypatch.setattr(settings(),'media_allowed_origins',api+','+rtsp)
            channels = connect(client, url, inputs, paths, api, rtsp)
            by_channel = dict(zip(channels.values(), names, strict=True))
            pool = stack.enter_context(ThreadPoolExecutor(len(names)))
            jobs = [pool.submit(video.watch_once,wid) for _ in names]
            end = time.monotonic()+90
            while not all(j.done() for j in jobs):
                assert time.monotonic()<end and all(p.poll() in (None, 0) for p in pubs)
                if process_once(workspace_id=wid,kinds=['process_observation'],deliver=False):
                    process_workspace(wid)
                time.sleep(.08)
            assert all(j.result() for j in jobs)
            if not repeat:
                assert all(p.wait(timeout=5)==0 for p in pubs)
        while process_once(workspace_id=wid,kinds=['process_observation'],deliver=False):
            process_workspace(wid)
        engine().dispose()
        with Session(engine()) as db:
            data = {by_channel[w.channel_id]:w.data for w in db.scalars(
                    select(Watch).filter_by(workspace_id=wid))}
        summary = {}
        monitors = {r['channel_id']:r for r in _ok(client.get(url+'/video-watch?compact=true'))['rows']
                    if r['current']}
        total = 0
        for subject,cid in channels.items():
            name = by_channel[cid]
            folder, rows = refs[name]
            shots = captured[name]
            assert data[name]['capture']['samples']==len(shots)>10
            assert not data[name].get('lease')
            positions, original = {}, {}
            cycle = 0
            for i, r in enumerate(shots):
                k = r['frame']
                if i and k < shots[i-1]['frame']:
                    cycle += 1
                r['cycle'] = cycle
                original[r['ordinal']] = (folder/f'{k:06d}.jpg').read_bytes()
                positions[r['ordinal']] = cycle*len(rows) + k
            assert len(original) == len(shots)
            assert repeat or (not cycle and len(rows)-shots[-1]['frame']<=12)
            alarms, tasks = saved(wid,original,len(rows),source_id=inputs[subject]['source_id'],
                                   positions=positions)
            monitor = monitors[cid]
            review = url+'/video-watch/'+monitor['grant_id']+'/review'
            page = _ok(client.get(review+'?view=hints'))
            assert monitor['pending_hints'] == page['hints'] == len(page['frames'])
            hints = []
            for i,item in enumerate(page['frames']):
                raw = client.get(review+'/hint/'+item['id'])
                assert raw.status_code == 200 and raw.content in original.values()
                frame = clocks[name][sha256(raw.content).hexdigest()]
                hints.append(dict(frame=frame,wide=item.get('wide_hint')))
                if monitor.get('wide_hint',{}).get('position') == i:
                    assert item['id'] == monitor['wide_hint']['id'] and item.get('wide_hint')
            assert bool(monitor.get('wide_hint')) == any(r['wide'] for r in hints)
            if name == 'neg07':
                assert not monitor.get('wide_hint')
            total += len(tasks)
            summary[name] = dict(samples=shots, records=alarms, hints=hints, end_issue=data[name].get('issue'),
                                 completed=not bool(data[name].get('issue')), length=len(rows))
        # A later playback must never be credited as a successful first pass.
        for name, d in summary.items():
            d['first_pass_alarm'] = any(r['cycle']==0 for r in d['records'])
            d['missed_first_pass'] = name.startswith('pos') and not d['first_pass_alarm']
        path = Path(os.environ['GA_FIRE_REPEAT_WIRE'])/('loop.json' if repeat else 'once.json')
        with path.open('x') as output:
            json.dump(dict(clips=summary, evidence=False, acceptance=False), output, allow_nan=False)
        assert _ok(client.get(url+'/alerts'))['total'] == total
        assert all(d['completed'] == repeat for d in summary.values())
        for name, d in summary.items():
            _, rows = refs[name]
            assert all(abs(r['score'] - rows[r['frame']]['primary']) < 1e-5 for r in d['samples'])
            assert bool(d['records']) == any(r['alarm'] for r in d['samples'])
            if not repeat:
                assert d['end_issue'] == '未收到现场画面'
        assert summary['pos02']['first_pass_alarm']
        assert not summary['neg07']['records']
        # Known detector limitation in this controlled smoke clip. The publisher
        # starts before discovery. Only ten frames at the very start cross 0.5.
        opening = {i for i,r in enumerate(refs['pos13'][1]) if r['primary'] >= .5}
        assert opening == {1,3,4,5,6,7,8,12,13,14}
        smoke = summary['pos13']
        assert smoke['samples'][0]['frame'] > max(opening)
        assert smoke['missed_first_pass']
        assert bool(smoke['records']) == repeat
        assert all(r['cycle'] > 0 and r['frame'] in opening for r in smoke['records'])

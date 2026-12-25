"""Single-pass, local RTSP integration. Use only a disposable database and private captures."""
from contextlib import ExitStack
from hashlib import sha256
from itertools import groupby
from pathlib import Path
from shutil import copyfile
import json
import os
import time

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents.config import settings
from generic_agents.db import engine
from generic_agents.fire_media_clock import UNKNOWN
from generic_agents.fire_review import FireFrame
from generic_agents.industry_automation import IndustryAlarm
from generic_agents.industry_video import IndustryVideoWatch
from generic_agents.models import Audit,Observation,VideoReadReservation,now
from scripts import fire_singlepass as trial
from tests import test_fire_rtsp_duty as duty

SEAL = 'b9651d6fe722a7c9ad3f0f00c0908d46514b90d21bb344369aeb1a2b893421fc'
SMOKE_SEAL = '833b435685aa2a9b0f90b257af4673a759741367ce6553ee800e2287443ea108'
FIRES = {'opening':['pos13','pos03','pos06','pos01'],
         'distant':['pos07','pos05','pos04','pos02'],
         'changing':['pos08','pos09','pos10','pos11','pos12']}
WAVES = {'short':['neg01','neg03','neg05','neg06'],
         'extended':['neg02','neg04','neg07','neg08','neg09']}


def read(directory,name,seal=SEAL):
    index = json.loads(trial.wire.checked(directory/'index.json',seal))
    data = json.loads(trial.wire.checked(directory/(name+'.json'),index['files'][name]))
    clip = directory/(name+'.mkv')
    assert not clip.is_symlink() and trial.pin(clip)==data['media']
    return clip,data


def persisted(wid,mapping,channels):
    results = {}
    with Session(engine()) as db:
        for name,info in mapping.items():
            def items(model):
                return list(db.scalars(select(model).join(Observation,Observation.id==model.signal)
                    .where(model.workspace_id==wid,Observation.workspace_id==wid,
                           Observation.source_id==info['source_id'])))
            signals = items(FireFrame)
            hints = [s.data['sha'] for s in signals if s.data.get('hint')]
            alarms = db.scalars(select(IndustryAlarm).join(Observation,Observation.id==IndustryAlarm.signal_id)
                .where(IndustryAlarm.workspace_id==wid,Observation.workspace_id==wid,
                       Observation.source_id==info['source_id'])).all()
            watch, = db.scalars(select(IndustryVideoWatch).filter_by(
                workspace_id=wid,channel_id=channels[name])).all()
            segments,failures = {},[]
            for event in db.scalars(select(Audit).filter_by(workspace_id=wid,object_id=watch.id)
                    .where(Audit.action.in_(['industry.video.captured','industry.video.interrupted']))
                    .order_by(Audit.created_at)):
                cut = event.action=='industry.video.interrupted'
                if cut:
                    failures.append({k:event.data.get(k) for k in ('stage','reason','error')})
                cap = event.data.get('capture') if cut else event.data
                if not cap:
                    continue
                receipt = cap['receipt']
                permit = db.get(VideoReadReservation,receipt)
                assert permit.workspace_id==wid and permit.channel_id==channels[name]
                assert segments.setdefault(receipt,cap)==cap
            results[name] = dict(hints=sorted(hints),alarms=len(alarms),tasks=len({r.task_id for r in alarms}),
                                 segments=segments,interruptions=failures)
    return results


def outcome(ref,rows,db):
    series = ref['frames']
    guard = ref.get('neutral',series[0]['jpeg'])
    assert rows
    selected = []
    for receipt,batches in groupby(rows,key=lambda r:r['receipt']):
        items = list(batches)
        assert receipt and all(b['sequence']==a['sequence']+1 for a,b in zip(items,items[1:]))
        frames = [f for r in items for f in r['frames']]
        if frames[0]['pts']==UNKNOWN:
            assert frames[0]['jpeg']==guard
            frames = frames[1:]
        if any(f['jpeg']!=guard for f in frames):
            selected.extend(trial.bind(series,frames,ref.get('neutral')))
    assert selected and all(a[0]<b[0] for a,b in zip(selected,selected[1:]))
    ids = [i for i,_ in selected]
    positions = [series[i]['ms'] for i in ids]
    active = {shot['jpeg'] for _,shot in selected}
    recorded = [v for v in db['hints'] if v in active]
    assert all(v in active or v==guard for v in db['hints'])
    assert not any(f['alarm'] for r in rows for f in r['frames'] if f['jpeg']==guard)
    gaps = [y-x for x,y in zip(positions,positions[1:])]
    return dict(source=ref['source'],duration=ref['exposure_seconds'],samples=len(ids),frames=ids,
        missing_start_ms=positions[0],missing_end_ms=series[-1]['ms']-positions[-1],max_gap_ms=max(gaps),
        sampled_ms=sum(t for t in gaps if t<=1000),gaps_over_second=sum(t>1000 for t in gaps),
        alarms=db['alarms'],tasks=db['tasks'],hints=len(recorded),guard_hints=len(db['hints'])-len(recorded),
        alert_samples=sum(bool(f['alarm']) for _,f in selected),
        camera_change=sum(bool(f['changed']) for _,f in selected),
        recovered=sum(bool(f['recovered']) for _,f in selected))


def check_receipt(rows,receipt,stats):
    from generic_agents.fire_interval import MAX_UNSAMPLED
    # A confirmed adjacent picture is added to the inference batch after decoding.
    frames = [f for r in rows if r['receipt']==receipt for f in r['frames']]
    extra = [f for f in frames if f.get('adjacent')]
    assert len(frames)-len(extra)==stats['samples']==stats['decode_samples']
    if extra or stats.get('adjacent'):
        checks = stats.get('adjacent',{})
        interval = sum('side' in f['adjacent'] for f in extra)
        # Several agreeing candidates in a batch can contribute just one photo.
        assert interval<=checks.get('interval_confirmed',0)<=MAX_UNSAMPLED*interval
        assert len(extra)-interval<=checks.get('confirmed',0)<=2*(len(extra)-interval)
        originals = {(f['ordinal'],f['pts'],f['jpeg']) for f in frames if not f.get('adjacent')}
        for f in extra:
            proof = f['adjacent']
            assert f['alarm'] and (proof['trigger_ordinal'],proof['trigger_pts_us'],
                                   proof['trigger_sha']) in originals
            assert (f['ordinal'],f['pts'],f['jpeg']) not in originals


def test_recovered_photos_have_an_anchor_but_are_not_new_decoded_samples():
    anchor = dict(ordinal=6,pts=600000,jpeg='a')
    candidate = dict(ordinal=5,pts=500000,jpeg='b',alarm=True,adjacent=dict(
        side='end',trigger_ordinal=6,trigger_pts_us=600000,trigger_sha='a'))
    rows = [dict(receipt='one',frames=[candidate,anchor])]
    counts = dict(samples=1,decode_samples=1,adjacent=dict(interval_confirmed=2))
    check_receipt(rows,'one',counts)
    for changed in ({'samples':2},{'decode_samples':2},{'adjacent':{}},
                    {'adjacent':dict(interval_confirmed=4)}):
        with pytest.raises(AssertionError):
            check_receipt(rows,'one',{**counts,**changed})
    anchor['jpeg'] = 'other'
    with pytest.raises(AssertionError):
        check_receipt(rows,'one',counts)


def full_window(result):
    return max(result[k] for k in ('missing_start_ms','missing_end_ms','max_gap_ms')) <= 1000


def test_alignment_separates_identical_images_by_time_and_excludes_guards():
    frames = [dict(ms=i*100,jpeg=c) for i,c in enumerate('gabcb')]
    shots = [dict(pts=100000*i+321,jpeg=c) for i,c in enumerate('gabcbg')]
    assert [i for i,_ in trial.bind(frames,shots)]==[1,2,3,4]
    for altered in (shots[::-1],shots[:2],shots+[shots[-1]],
                    [*shots[:2],dict(shots[2],jpeg='x'),*shots[3:]],
                    [*shots[:2],dict(shots[2],jpeg='g'),*shots[3:]],
                    [*shots[:2],dict(shots[2],pts=204000),*shots[3:]]):
        with pytest.raises(ValueError):
            trial.bind(frames,altered)


def test_first_smoke_picture_is_not_a_startup_frame():
    frames = [dict(ms=i*100,jpeg=c) for i,c in enumerate('abc')]
    shots = [dict(pts=i*100000,jpeg=c) for i,c in enumerate('xabcx')]
    assert [i for i,_ in trial.bind(frames,shots,'x')]==[0,1,2]
    for altered in ([*shots[:1],dict(shots[1],jpeg='x'),*shots[2:]],
                    [*shots[:2],dict(shots[2],jpeg='x'),*shots[3:]]):
        with pytest.raises(ValueError,match='Guard inside'):
            trial.bind(frames,altered,'x')
    with pytest.raises(ValueError,match='Ambiguous'):
        trial.bind(frames,shots,'a')


def test_sampling_excludes_unobserved_time_and_separates_guard_hints():
    series = [dict(ms=t,jpeg=c) for t,c in zip([0,100,400,1600,1700],'gabcd',strict=True)]
    frames = [dict(pts=f['ms']*1000,jpeg=f['jpeg'],alarm=False,changed=False,recovered=False)
              for f in series]
    ref = dict(source='camera',frames=series,exposure_seconds=1.7)
    batch = dict(receipt='ok',sequence=1,frames=frames)
    db = dict(hints=['g','b'],alarms=0,tasks=0)
    stats = outcome(ref,[batch],db)
    assert stats['samples']==4 and stats['sampled_ms']==400 and not full_window(stats)
    assert stats['hints']==stats['guard_hints']==1
    for key in ('missing_start_ms','missing_end_ms','max_gap_ms'):
        assert not full_window({**stats,'max_gap_ms':100,key:1001})
    frames[0]['alarm'] = True
    with pytest.raises(AssertionError):
        outcome(ref,[batch],db)


def verify_recovery(path, wave):
    events = [json.loads(s) for s in path.read_text().splitlines()]
    fault, = [e for e in events if e['stage']=='interrupted']
    successes = [e for e in events if e['stage']=='completed']
    assert any(e['provider']=='coreml' and e['when']<fault['when'] for e in successes)
    retried, = [e for e in successes if e['request']==fault['request']]
    assert retried['provider']=='cpu_parallel' and retried['when']>fault['when']
    if wave=='extended':
        assert any(e['provider']=='coreml' and e['when']>=fault['when']+120 for e in successes)


def alarm_photos(client,url,wid,mapping,names,media,traces):
    """Read each persisted alarm through the task API, including merged alarms."""
    result = {}
    with Session(engine()) as db:
        for key,tag,(_,ref),trace in zip(mapping,names,media,traces,strict=True):
            source = mapping[key]['source_id']
            indices = {f['jpeg']:i for i,f in enumerate(ref['frames'])}
            assert len(indices)==len(ref['frames']) and ref['neutral'] not in indices
            frames = []
            alerts = db.scalars(select(IndustryAlarm).join(Observation,Observation.id==IndustryAlarm.signal_id)
                .where(IndustryAlarm.workspace_id==wid, Observation.workspace_id==wid,
                       Observation.source_id==source).order_by(IndustryAlarm.created_at)).all()
            for a,record in zip(alerts,trace['alarms'],strict=True):
                response = client.get(url+'/tasks/'+a.task_id+'/frames/'+a.signal_id)
                assert response.status_code==200 and 'no-store' in response.headers['cache-control']
                index = indices[sha256(response.content).hexdigest()]
                frames.append(dict(index=index,ms=ref['frames'][index]['ms'],**record))
            result[tag] = frames
    return result


@pytest.mark.parametrize('wave',list(FIRES))
@pytest.mark.skipif(not os.getenv('GA_FIRE_SINGLE_SMOKE'),reason='Private first-playback delivery')
def test_first_playback(client,account,monkeypatch,tmp_path,wave):
    assert sorted(sum(FIRES.values(),[]))==list(trial.SMOKE)
    assert settings().video_watch_adjacent and settings().video_watch_interval_review
    run_trial(client,account,monkeypatch,tmp_path,wave,FIRES[wave],
              Path(os.environ['GA_FIRE_SINGLE_SMOKE']),SMOKE_SEAL)


@pytest.mark.parametrize('wave',list(WAVES))
@pytest.mark.skipif(not os.getenv('GA_FIRE_SINGLE_PASS'),reason='Private camera controls')
def test_unlooped_recordings(client,account,monkeypatch,tmp_path,wave):
    run_trial(client,account,monkeypatch,tmp_path,wave,WAVES[wave],
              Path(os.environ['GA_FIRE_SINGLE_PASS']),SEAL)


def run_trial(client,account,monkeypatch,tmp_path,wave,names,root,seal):
    positive = seal==SMOKE_SEAL
    output = root/wave
    output.mkdir(mode=0o700,exist_ok=False)
    media = [read(root/'video',name,seal) for name in names]
    interrupt = os.getenv('GA_TEST_FIRE_SINGLE_PASS_FAULT')=='1'
    if interrupt:
        assert os.environ['GA_SMOKE_PROVIDER']=='coreml'
        assert os.environ['GA_SMOKE_RECOVERY_PROVIDER']=='cpu_parallel'
        # Short wave fails on real footage. Long wave allows the full 120s cooldown.
        guards = [m[1]['frames'][0]['jpeg'] for m in media] if wave=='short' else []
        monkeypatch.setenv('GA_TEST_FIRE_GUARDS',json.dumps(guards))
    assert settings().video_watch_readers>=len(media)
    for station in duty._station(client,account):
        wid,url,_,change,_ = station
        duty._ok(change('stop'))
        mapping = dict(duty.devices(client,url,count=len(names)))
        with ExitStack() as stack:
            api,rtsp,paths,senders = duty.gateway(stack,[m[0] for m in media],tmp_path,
                                                 repeat=False,passthrough=True)
            monkeypatch.setenv('GA_MEDIA_ALLOWED_ORIGINS',api+','+rtsp)
            monkeypatch.setattr(settings(),'media_allowed_origins',api+','+rtsp)
            channels = duty.connect(client,url,mapping,paths,api,rtsp,keep_open=True)
            if positive:
                _,browser = stack.enter_context(duty._duty_browser(
                    client,account,station,monkeypatch,tmp_path,viewer=duty.__file__))
            began = now()
            trial.save(output/'channels.json',dict(zip(names,channels.values(),strict=True)))
            with duty.runner(wid,tmp_path,trace=True) as worker:
                deadline = time.monotonic()+max(m[1]['exposure_seconds'] for m in media)+55
                while any(p.poll() is None for p in senders):
                    assert time.monotonic()<deadline and worker.poll() is None
                    time.sleep(.5)
                assert all(p.returncode==0 for p in senders)
                time.sleep(2)
                assert worker.poll() is None
            for file in ['committed.jsonl','worker.log','recovery.jsonl']:
                if (tmp_path/file).exists():
                    copyfile(tmp_path/file,output/file)
            traces = duty.records(wid,channels,mapping,began)
            if positive:
                deadline = time.monotonic()+15
                while True:
                    opened = [a for t in traces for a in t['alarms'] if a['new']]
                    if all(a['shown'] is not None for a in opened) or time.monotonic()>=deadline:
                        break
                    time.sleep(.35)
                    traces = duty.records(wid,channels,mapping,began)
                (tmp_path/'total').write_text(str(len(opened)))
                (tmp_path/'total').rename(tmp_path/'stop')
                assert browser.wait(timeout=30)==0
                copyfile(tmp_path/'delivery.png',output/'delivery.png')
                assert int((tmp_path/'visible').read_text())==len(opened)
                same = int((tmp_path/'same-camera').read_text())
                # All test cameras have distinct subjects and a single activation.
                # Compare signed intake times from the task list, never infer a shared fire.
                expected = sum(max(0,sum(a['new'] for a in t['alarms'])-1) for t in traces)
                trial.save(output/'comparison.json',dict(pending=len(opened),intervals=same,expected=expected))
                assert same==expected
            before = persisted(wid,mapping,channels)
            trial.save(output/'snapshot.json',dict(traces=traces,counts=before))
            engine().dispose()
            assert persisted(wid,mapping,channels)==before
            if positive:
                photos = alarm_photos(client,url,wid,mapping,names,media,traces)
            raw = [json.loads(s) for s in (output/'committed.jsonl').read_text().splitlines()]
            results = {}
            for key,tag,(_,ref),ledger in zip(mapping,names,media,traces,strict=True):
                rows = [r for r in raw if r['channel']==channels[key]]
                stats = before[key]
                assert {r['receipt'] for r in rows}==stats['segments'].keys()
                for receipt,c in stats['segments'].items():
                    check_receipt(rows,receipt,c)
                assert stats['alarms']==len(ledger['alarms']) and len(stats['hints'])==ledger['hints']
                results[tag] = outcome(ref,rows,stats)
                if positive:
                    results[tag]['delivery'] = photos[tag]
                    results[tag]['extra'] = sum(bool(f.get('adjacent')) for r in rows for f in r['frames'])
                    assert {f['jpeg'] for r in rows for f in r['frames'] if f['alarm']} >= {
                        ref['frames'][e['index']]['jpeg'] for e in photos[tag]}
                duty.stop(client,url+'/video-watch',channels[key])
            assert not any(r['active'] for r in duty._ok(client.get(url+'/video-watch'))['rows'])
            print('sealed',wave,trial.save(output/'results.json',dict(inputs=seal,cameras=results,
                trace=trial.pin(output/'committed.jsonl'),ledger=trial.pin(output/'snapshot.json'),
                provider=os.getenv('GA_SMOKE_PROVIDER','cpu'),
                official_acceptance=False,live_evidence=False)),flush=True)
            assert all(full_window(r) for r in results.values()), 'Incomplete camera sampling'
            if positive:
                assert opened and all(a['shown'] is not None for a in opened)
                assert all(r['alarms']<=r['alert_samples'] for r in results.values())
            else:
                assert not any(r['alarms'] or r['tasks'] or r['alert_samples'] for r in results.values())
            if interrupt:
                verify_recovery(output/'recovery.jsonl',wave)
                assert all(r['recovered'] for r in results.values())

"""Live watch contracts on PostgreSQL with a controlled frame source."""
from datetime import timedelta
from io import BytesIO
from threading import Event
import time
from types import SimpleNamespace

from PIL import Image
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import industry_video_worker as video
from generic_agents.db import engine
from generic_agents.industry_automation import IndustryAlarm
from generic_agents.industry_video import IndustryVideoWatch as Watch
from generic_agents.models import Audit, Observation, VideoReadReservation, now
from tests.test_industry_video import station, process
from tests.test_setup_trial import _ok


def picture(color):
    output = BytesIO()
    Image.new('RGB',(152,100),color).save(output,'JPEG')
    return [(now(),output.getvalue())]


def start(client,station):
    wid,url,current,change,_ = station
    _ok(change('stop'))
    previous = current()
    option = previous['channels'][0]
    body = {key:previous[key] for key in ('grant_id','version','grant_version')}
    body.update(action='start',channel_id=option['id'],continuous=True,
                monitoring_consent=option['monitoring_consent'])
    assert client.put(url+'/video-watch',json=body).status_code==409
    body['monitoring_consent']=option['continuous_consent']
    _ok(client.put(url+'/video-watch',json=body))
    assert current()['continuous'] and current()['continuous_seconds']==60
    return wid,current,change


@pytest.mark.parametrize('once', [False,True])
def test_short_poll_is_scoped_to_imminent_continuous_handoff(client,station,monkeypatch,once):
    from generic_agents import industry_worker
    wid,current,_ = start(client,station)
    clock = [100.]
    waiting,finish = Event(),Event()
    deadlines = []
    def read(gw,ch,end,validate,submit):
        validate()
        deadlines.append(end)
        waiting.set()
        finish.wait(12)
        raise EOFError
    monkeypatch.setattr(video,'time',SimpleNamespace(monotonic=lambda:clock[0]))
    monkeypatch.setattr(video,'read_segment',read)
    monkeypatch.setattr(industry_worker,'process_workspace',lambda wid:0)
    monkeypatch.setattr('generic_agents.worker.process_once',lambda **kw:False)
    thread, = video.kick(wid,once=once)
    try:
        assert waiting.wait(10) and current()['streaming']
        clock[0] = deadlines[0]-4.01
        assert not video.handoff_due(wid)
        clock[0] = deadlines[0]-3
        assert not video.handoff_due('another-workspace')
        assert video.handoff_due(wid) is (not once)
        assert industry_worker.cycle(wid) is (not once)
        assert len(deadlines)==1
        clock[0] = deadlines[0]+5.01
        assert not video.handoff_due(wid)
    finally:
        finish.set()
        thread.join(10)
    assert not thread.is_alive()
    assert thread not in video._handoffs and thread not in video._running


def test_ordered_batches_deliver_before_disconnect_one_reservation(client,station,monkeypatch):
    wid,current,change = start(client,station)
    seen=[]
    def read(gw,ch,deadline,validate,submit):
        assert 45 < deadline-time.monotonic() <= 60
        assert current()['streaming'] and not video.watch_once(wid)
        for color in ('red','green','orange'):
            validate()
            submit(picture(color))
            seen.append(current()['latest']['alarm'])
            if len(seen)==1:
                process(wid)
                assert _ok(client.get(station[1]+'/alerts'))['total']==1
        assert current()['streaming']
    def infer(batch,*args):
        alarm=len(seen)!=1
        return [dict(smoke_probability=.81 if alarm else .01,secondary_score=.85 if alarm else .1,
                     alarm=alarm,follow_up=alarm,category='broad' if alarm else 'insufficient',reason='烟雾核查')]
    monkeypatch.setattr(video,'read_segment',read)
    monkeypatch.setattr(video,'infer',infer)
    assert video.watch_once(wid)
    assert seen==[True,False,True]
    process(wid)
    engine().dispose()
    assert not current()['streaming'] and not current()['issue']
    with Session(engine()) as db:
        ticket,=db.scalars(select(VideoReadReservation).filter_by(workspace_id=wid))
        assert ticket.data['receipt']['request']['seconds']==60
        audits=list(db.scalars(select(Audit).filter_by(workspace_id=wid,action='industry.video.frame')))
        assert {a.data['segment_batch'] for a in audits}=={1,3}
        assert {a.data['receipt'] for a in audits}=={ticket.id}
        assert len(db.scalars(select(IndustryAlarm).filter_by(workspace_id=wid)).all())==2


def test_stopping_during_second_batch_discards_result_and_keeps_first_receipt(client,station,monkeypatch):
    wid,current,change = start(client,station)
    infer=video.infer
    def stop(*args):
        _ok(change('stop'))
        return infer(*args)
    def read(gw,ch,deadline,validate,submit):
        submit(picture('red'))
        monkeypatch.setattr(video,'infer',stop)
        submit(picture('blue'))
    monkeypatch.setattr(video,'read_segment',read)
    assert video.watch_once(wid)
    engine().dispose()
    assert not current()['active'] and not current()['streaming']
    assert not video.watch_once(wid)
    with Session(engine()) as db:
        assert len(db.scalars(select(Observation).filter_by(workspace_id=wid)).all())==1
        assert not db.scalar(select(Watch).filter_by(workspace_id=wid)).data.get('lease')


def test_disconnect_after_a_valid_batch_is_recoverable_and_replay_safe(client,station,monkeypatch):
    wid,current,change = start(client,station)
    def failed(gw,ch,deadline,validate,submit):
        submit(picture('orange'))
        raise EOFError('stalled')
    monkeypatch.setattr(video,'read_segment',failed)
    assert video.watch_once(wid)
    first=current()
    assert first['issue'] and not first['streaming'] and first['frame']['alarm']
    assert not video.watch_once(wid)
    _ok(change('check'))
    monkeypatch.setattr(video,'read_segment',lambda g,c,d,v,submit:submit(picture('orange')))
    assert video.watch_once(wid)
    after=current()
    assert not after['issue'] and after['latest']['duplicate'] and first['frame']==after['frame']
    with Session(engine()) as db:
        assert len(db.scalars(select(VideoReadReservation).filter_by(workspace_id=wid)).all())==2
        assert len(db.scalars(select(Observation).filter_by(workspace_id=wid)).all())==1


def test_read_deadline_has_no_inference_grace_and_no_fallback(client,station,monkeypatch):
    wid,current,change = start(client,station)
    def deadline(gw,ch,end,validate,submit):
        stamp,image=picture('white')[0]
        submit([(stamp+timedelta(seconds=61),image)])
    monkeypatch.setattr(video,'read_segment',deadline)
    assert video.watch_once(wid)
    assert current()['issue'] and not current()['latest']
    with Session(engine()) as db:
        assert not db.scalar(select(Observation.id).filter_by(workspace_id=wid))
        with db.begin_nested():
            row=db.scalar(select(Watch).filter_by(workspace_id=wid))
            row.data={**row.data,'continuous':False}
            row.due=now()
        db.commit()
    assert not current()['current']
    assert video.watch_once(wid)
    with Session(engine()) as db:
        assert len(db.scalars(select(VideoReadReservation).filter_by(workspace_id=wid)).all())==1


def _sampled_pictures(*colors, gap=False):
    """Acquire the controlled sequence inside the open ticket, before processing.

    Real capture continues while the downstream workflow is busy. Running a
    full alarm cycle between calls to now() made slow SQL look like a camera
    outage and exercised the wrong branch in the duplicate-alert tests.
    """
    start = now()
    samples = []
    for i, color in enumerate(colors):
        elapsed = timedelta(milliseconds=250*i + (1800 if gap and i else 0))
        samples.append([(start + elapsed, picture(color)[0][1])])
    time.sleep(max(0, (samples[-1][0][0] - now()).total_seconds()))
    assert samples[-1][0][0] <= now()
    return samples


@pytest.mark.parametrize('case',['same','moved','signed','two_weak','missing_photo','separate_hint','gap'])
def test_near_threshold_repeat_requires_one_open_case_and_one_valid_camera_read(
        client,station,monkeypatch,case):
    from tests.test_industry_tasks import _post
    wid,current,change=start(client,station)
    path=station[1]
    events=[]
    def infer(batch,*args):
        box=[.63,.01,.99,.63]
        if case=='moved' and len(events)==2:
            box=[.01,.01,.37,.63]
        is_hot=len(events)==0 or len(events)==(3 if case=='two_weak' else 2)
        events.append(is_hot)
        return [dict(smoke_probability=.72 if is_hot else .42,alarm=is_hot,
            follow_up=is_hot,secondary_score=.63,box=box,follow_up_box=box if is_hot else None,
            secondary_box=[.1,.2,.2,.3] if case=='separate_hint' and len(events)==3 else None,
            category='broad' if is_hot else 'weak',reason='疑似烟雾')]
    def replay(gw,ch,deadline,validate,submit):
        start_frame, *later = _sampled_pictures('red','black',*(['white'] if case=='two_weak' else []),
                                                'orange', gap=case=='gap')
        submit(start_frame)
        process(wid)
        alarm,=_ok(client.get(path+'/alerts'))['items']
        if case=='signed':
            uri=path+'/tasks/'+alarm['id']
            duty=current.staff
            _post(duty,uri,_ok(duty.get(uri)),'accept')
        if case=='missing_photo':
            with Session(engine()) as db,db.begin():
                rec=db.scalar(select(Audit).filter_by(workspace_id=wid,action='industry.video.frame'))
                rec.data={**rec.data,'receipt':'unknown'}
        for frame in later:
            submit(frame)
    monkeypatch.setattr(video,'read_segment',replay)
    monkeypatch.setattr(video,'infer',infer)
    assert video.watch_once(wid)
    assert not current()['issue']
    process(wid)
    with Session(engine()) as db:
        alarms=db.scalars(select(IndustryAlarm).filter_by(workspace_id=wid)).all()
        assert len(alarms)==2
        assert len({a.task_id for a in alarms})==(1 if case=='same' else 2)
    if case=='same':
        case_id=_ok(client.get(path+'/alerts'))['items'][0]['id']
        task=_ok(client.get(path+'/tasks/'+case_id))
        assert len([r for r in task['incident_evidence']['items'] if r['triggered']])==2


@pytest.mark.parametrize('case',['same','drift','legacy_drift','damaged_anchor','skipped_batch'])
def test_repeat_cannot_walk_away_from_first_alarm(client,station,monkeypatch,case):
    wid,current,_=start(client,station)
    # Adjacent broad boxes overlap by 56.5%, but the two ends share only 28.6%.
    lefts=iter([.02,.02,.12,.12,.22] if 'drift' in case else [.02]*5)
    flags=iter([True,False,True,False,True])

    def infer(batch,*args):
        x,hot=next(lefts),next(flags)
        box=[x,.01,x+.36,.63]
        return [dict(smoke_probability=.72 if hot else .42,alarm=hot,follow_up=hot,
            secondary_score=.63,box=box,follow_up_box=box if hot else None,
            category='broad' if hot else 'weak',reason='疑似烟雾')]

    def replay(gw,ch,deadline,validate,submit):
        red, black, orange, white, purple = _sampled_pictures('red','black','orange','white','purple')
        submit(red)
        process(wid)
        submit(black)
        submit(orange)
        process(wid)
        submit(white)
        submit(purple)

    monkeypatch.setattr(video,'read_segment',replay)
    monkeypatch.setattr(video,'infer',infer)
    assert video.watch_once(wid)
    assert not current()['issue']
    with Session(engine()) as db,db.begin():
        frames=db.scalars(select(Audit).filter_by(workspace_id=wid,action='industry.video.frame'))
        by_batch={r.data['segment_batch']:r for r in frames}
        a,b,c=(by_batch[i] for i in (1,3,5))
        assert b.data['repeat_of']==a.object_id
        if case=='legacy_drift':
            # A queued frame from an earlier worker may have a sliding anchor.
            c.data={**c.data,'repeat_of':b.object_id}
        elif case=='damaged_anchor':
            a.data={**a.data,'receipt':'unknown'}
        elif case=='skipped_batch':
            c.data={**c.data,'segment_batch':7}
        elif case=='drift':
            assert 'repeat_of' not in c.data
        else:
            assert c.data['repeat_of']==b.object_id
        signals=a.object_id,b.object_id,c.object_id
    process(wid)
    engine().dispose()
    with Session(engine()) as db:
        alarms=list(db.scalars(select(IndustryAlarm).filter_by(workspace_id=wid)))
        assert len(alarms)==3
        mapping={r.signal_id:r.task_id for r in alarms}
        first,second,third=(mapping[k] for k in signals)
        assert first==second
        assert (third==first)==(case=='same')
    if case in ('same', 'drift', 'legacy_drift'):
        path = station[1]+'/tasks/'+first
        expected = [signals[0], signals[2] if case=='same' else signals[1]]
        for user in (client,current.staff):
            engine().dispose()
            items = _ok(user.get(path))['incident_evidence']['items']
            pair = [r for r in items if r.get('same_camera_pair')]
            assert [i['frame'] for i in sorted(pair, key=lambda r:r['observed_at'])]==expected
            assert all(i.get('smoke_regions') for i in pair)
        if case!='same':
            other=_ok(client.get(station[1]+'/tasks/'+third))['incident_evidence']['items']
            assert not any(i.get('same_camera_pair') for i in other)


def test_camera_eof_does_not_discard_partial_batch_or_keep_network_open():
    import os
    import struct
    from generic_agents.industry_video_segment import batches
    class Socket:
        stopped=False
        def poll(self):
            return None if not self.stopped else -1
        def kill(self):
            self.stopped=True
    proc=Socket()
    read,write=os.pipe()
    frames=[picture(color)[0][1] for color in ['red','blue','white']]
    with os.fdopen(write,'wb') as output:
        for frame in frames:
            output.write(struct.pack('>I',len(frame))+frame)
    collected=[]
    with os.fdopen(read,'rb') as proc.stdout:
        with pytest.raises(EOFError):
            batches(proc,time.monotonic()+3,collected.extend)
    assert proc.stopped and [frame for _,frame in collected]==frames


def test_receiver_lease_expires_before_retry(client,station,monkeypatch):
    wid,current,change=start(client,station)
    p,identity,old,_=video._claim(wid)
    assert not video._claim(wid)
    with Session(engine()) as db,db.begin():
        row=db.get(Watch,identity)
        row.due=now()-timedelta(seconds=1)
    def capture(gw,ch,end,validate,submit):
        validate()
        video._blocked(p,identity,old,'save',RuntimeError())
        assert current()['streaming']
        submit(picture('blue'))
    monkeypatch.setattr(video,'read_segment',capture)
    assert video.watch_once(wid)
    assert not current()['issue'] and current()['frame']['alarm']

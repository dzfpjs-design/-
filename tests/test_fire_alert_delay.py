"""Delayed delivery must never turn expired camera frames into fresh evidence."""
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents.db import engine
from generic_agents import industry_worker as alerts, industry_video_worker as video
from generic_agents import industry_observation as observations
from generic_agents.industry_automation import IndustryAlarm
from generic_agents.models import Audit, Job, now, VideoReadReservation
from tests.test_industry_video import station, process, sample
from tests.test_fire_continuity import stream, alarms
from tests.test_setup_trial import _ok


def _age(monkeypatch):
    late=now()+timedelta(days=1,seconds=5)
    monkeypatch.setattr(observations,'now',lambda:late)


def test_late_alarm_is_visible_once_but_cannot_be_used_as_current_reading(client,station,monkeypatch):
    wid,url,current,change,_=station
    assert video.watch_once(wid)
    signal=current()['frame']['signal']
    _age(monkeypatch)
    process(wid)
    engine().dispose()
    alerts.process_workspace(wid)
    feed=_ok(client.get(url+'/alerts'))
    assert feed['total']==1 and '延迟' in feed['items'][0]['title']
    path=url+'/tasks/'+feed['items'][0]['id']
    task=_ok(client.get(path))
    assert '重新核查' in task['description']
    assert task['alert']['waiting'] and not task['incident_evidence']['items']
    assert task['incident_evidence']['late_frames'][0]['frame']==signal
    assert client.get(path+'/frames/'+signal).content==sample()[0][1]
    with Session(engine()) as db:
        assert len(db.scalars(select(IndustryAlarm).filter_by(workspace_id=wid)).all())==1
        assert len(db.scalars(select(VideoReadReservation).filter_by(workspace_id=wid)).all())==1
    _ok(change('stop'))
    assert not _ok(client.get(path))['incident_evidence'].get('late_frames')
    assert client.get(path+'/frames/'+signal).status_code==404


def test_late_frame_never_resurfaces_after_stop_or_restart_of_watch(client,station,monkeypatch):
    wid,url,current,change,_=station
    assert video.watch_once(wid)
    _ok(change('stop'))
    _age(monkeypatch)
    process(wid)
    assert _ok(client.get(url+'/alerts'))['total']==0
    _ok(change('start'))
    alerts.process_workspace(wid)
    assert _ok(client.get(url+'/alerts'))['total']==0


def test_invalid_video_read_receipt_cannot_start_late_incident(client,station,monkeypatch):
    wid,url,current,change,_=station
    assert video.watch_once(wid)
    with Session(engine()) as db,db.begin():
        reservation=db.scalar(select(VideoReadReservation).filter_by(workspace_id=wid))
        reservation.data={**reservation.data,'receipt_hash':'0'*64}
    _age(monkeypatch)
    process(wid)
    assert _ok(client.get(url+'/alerts'))['total']==0


def test_late_notice_can_be_signed_and_never_absorbs_fresh_alert_or_trains(client,station,monkeypatch):
    from generic_agents.industry_task_models import IndustryTask
    from tests.test_fire_review import _archive, _endpoint
    from tests.test_industry_observation import _ingest
    from tests.test_industry_tasks import _post
    wid,url,current,change,sensor=station
    review=_endpoint(url,current)
    assert video.watch_once(wid)
    with monkeypatch.context() as patch:
        _age(patch)
        process(wid)
    item,=_ok(client.get(url+'/alerts'))['items']
    path=url+'/tasks/'+item['id']
    actor=current.staff
    task=_ok(actor.get(path))
    assert task['can_handle']
    assert not task['incident_evidence']['items']
    signed=_post(actor,path,task,'accept')
    assert signed['accepted_at']
    engine().dispose()
    assert _ok(actor.get(path))['accepted_at']==signed['accepted_at']
    _ingest(client,sensor,{'smoke_concentration':87})
    alerts.process_workspace(wid)
    fresh,=_ok(client.get(url+'/alerts'))['items']
    assert fresh['id']!=item['id'] and '延迟' not in fresh['title']
    with Session(engine()) as db,db.begin():
        _archive(db.get(IndustryTask,item['id']))
    assert _ok(client.get(review))['pending']==0


def test_alarm_processing_precedes_unrelated_inbox_without_starvation(client,station,monkeypatch):
    from uuid import uuid4
    from generic_agents import fire_notice,worker
    from generic_agents.models import Observation
    wid,url,current,change,sensor=station
    stamp=now()
    body={key:sensor[key] for key in ('source_id','extractor_id','entity_id')}
    body.update(attributes={'smoke_concentration':0},startup_mode='automatic',
                source_record_id=str(uuid4()),observed_at=stamp.isoformat(),business_day=stamp.date().isoformat())
    ordinary=_ok(client.post('/api/observations',json=body))['id']
    assert not fire_notice.pending_job(wid)
    assert video.watch_once(wid)
    alarm=fire_notice.pending_job(wid)
    assert alarm and not fire_notice.pending_job(str(uuid4()))
    with Session(engine()) as db:
        assert db.get(Job,alarm).data['observation_id']==current()['frame']['signal']
    order=[]
    process_one=worker.process_once
    def run(*args,**kw):
        order.append(kw.get('job_id'))
        return process_one(*args,**kw)
    monkeypatch.setattr(worker,'process_once',run)
    monkeypatch.setattr(video,'kick',lambda *a,**kw:())
    assert alerts.cycle(wid)
    assert order[:2]==[alarm,None] and not fire_notice.pending_job(wid)
    with Session(engine()) as db:
        assert db.get(Observation,ordinary).status=='processed'
    assert _ok(client.get(url+'/alerts'))['total']==1


def test_delayed_receipts_only_merge_on_one_unbroken_track(stream,station,client,monkeypatch):
    from tests import test_industry_video as camera
    wid,observe=stream
    _,url,_,_,_=station
    with monkeypatch.context() as hold:
        hold.setattr(camera,'process_workspace',lambda _:None)
        first=observe(0)
        same=observe(190)
    _age(monkeypatch)
    alerts.process_workspace(wid)
    seen=alarms(wid)
    assert seen[first]==seen[same]
    notice=_ok(client.get(url+'/tasks/'+seen[first]))['incident_evidence']
    assert not notice['items'] and {f['frame'] for f in notice['late_frames']}=={first,same}
    split=observe(380,box=(.7,.1,.8,.2))
    assert alarms(wid)[split]!=seen[first]

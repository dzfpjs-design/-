"""Replay real database transactions with a controlled clock and decoder."""
from datetime import datetime, timedelta
from io import BytesIO

import pytest
from PIL import Image
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from generic_agents import industry_video_worker as video_worker, media_monitor, models
from generic_agents.db import engine
from generic_agents.industry_automation import IndustryAlarm
from generic_agents.industry_task_models import IndustryTask
from generic_agents.models import Audit, now
from tests.test_industry_video import station, process


@pytest.fixture
def stream(station, monkeypatch):
    wid, url, current, change, sensor = station

    class Clock(datetime):
        elapsed = 0

        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + timedelta(seconds=cls.elapsed)

    def capture(*args):
        buf = BytesIO()
        Image.new('RGB', (120, 90), (20, Clock.elapsed // 256, Clock.elapsed % 256)).save(
            buf, 'JPEG', quality=100)
        return [(now(), buf.getvalue())]

    monkeypatch.setattr(models, 'datetime', Clock)
    monkeypatch.setattr(media_monitor, 'clock', lambda db: now())
    monkeypatch.setattr(video_worker, 'capture', capture)

    def observe(seconds, box=(.1, .2, .3, .4), alarm=True, interrupt=False):
        Clock.elapsed = seconds
        if interrupt:
            def failed_capture(*args):
                raise TimeoutError()
            with monkeypatch.context() as temporary:
                temporary.setattr(video_worker, 'capture', failed_capture)
                assert video_worker.watch_once(wid) and current()['issue']
            return None
        monkeypatch.setattr(video_worker, 'infer', lambda *args: [dict(
            smoke_probability=.81 if alarm else .01, secondary_score=.9,
            alarm=alarm, follow_up=alarm, follow_up_box=list(box), box=list(box),
            category='alert' if alarm else 'insufficient', reason='监测结果')])
        assert video_worker.watch_once(wid)
        latest = current()['latest']
        assert latest['alarm'] is alarm
        if 'signal' in latest:
            # The queue uses the PostgreSQL wall clock, independent of the camera clock.
            with Session(engine()) as db, db.begin():
                db.execute(update(models.Job).filter_by(workspace_id=wid,
                    status="queued", kind="process_observation").values(available_at=func.clock_timestamp()))
            process(wid)
        return latest.get('signal')

    return wid, observe


def alarms(wid):
    with Session(engine()) as db:
        return dict(db.execute(select(IndustryAlarm.signal_id, IndustryAlarm.task_id)
            .filter_by(workspace_id=wid)).all())


def test_live_alarm_survives_first_window_and_keeps_evidence(stream):
    wid, observe = stream
    signals = [observe(t) for t in range(0, 1141, 190)]
    assert None not in signals
    linked = alarms(wid)
    assert set(signals) == set(linked)
    assert len(set(linked.values())) == 1
    with Session(engine()) as db:
        task = db.get(IndustryTask, linked[signals[0]])
        assert task.urgent and task.status != 'completed'
        events = list(db.scalars(select(Audit).filter_by(workspace_id=wid,
            object_id=task.id, action='industry.alert.linked')))
        assert {e.data['signal_id'] for e in events} == set(signals[1:])


@pytest.mark.parametrize('condition', [
    'gap', 'moved', 'manual_check', 'clear', 'not_detected', 'missing_box',
    'changed_endpoint', 'changed_model', 'unverified_receipt', 'stop_restart', 'timeout',
])
def test_uncertain_continuity_opens_fresh_urgent_case(stream, station, condition):
    wid, observe = stream
    change = station[3]
    prior = [observe(t) for t in range(0, 761, 190)]
    first_task = alarms(wid)[prior[0]]
    assert set(alarms(wid).values()) == {first_task}
    stamp = 950
    kwargs = {}
    if condition == 'gap':
        stamp = 1005  # still live under the 300 second grant
    elif condition == 'moved':
        kwargs['box'] = (.5, .2, .7, .4)
    elif condition == 'missing_box':
        kwargs['box'] = ()
    elif condition == 'manual_check':
        assert change('check').status_code == 200
    elif condition == 'stop_restart':
        assert change('stop').status_code == 200
        assert change('start').status_code == 200
    elif condition == 'not_detected':
        assert observe(840, alarm=False) is None
    elif condition == 'timeout':
        observe(840, interrupt=True)
    elif condition == 'clear':
        with Session(engine()) as db, db.begin():
            task = db.get(IndustryTask, first_task)
            task.history = [*task.history, dict(findings={'field': 'clear'})]
    else:
        with Session(engine()) as db, db.begin():
            record = db.scalar(select(Audit).filter_by(workspace_id=wid,
                object_id=prior[-1], action='industry.video.frame'))
            field = {'changed_model': 'models', 'changed_endpoint': 'endpoint',
                     'unverified_receipt': 'receipt'}[condition]
            record.data = {**record.data, field: models.uid()}
    fresh = observe(stamp, **kwargs)
    linked = alarms(wid)
    assert set(linked) == {*prior, fresh}
    assert linked[fresh] != first_task
    with Session(engine()) as db:
        assert db.get(IndustryTask, linked[fresh]).urgent

@pytest.mark.parametrize('condition', ['moved','quiet','outage','revoked','changed_proof'])
def test_separate_smoke_inside_window_is_not_silenced(stream, station, client, condition):
    wid,observe=stream
    _,url,_,change,_=station
    first=observe(0)
    previous=alarms(wid)[first]
    if condition=='quiet':
        assert observe(35,alarm=False) is None
    elif condition=='outage':
        observe(30,interrupt=True)
    elif condition=='revoked':
        assert change('stop').status_code==200
        assert change('start').status_code==200
    elif condition=='changed_proof':
        with Session(engine()) as db,db.begin():
            event=db.scalar(select(Audit).filter_by(workspace_id=wid,object_id=first,
                                                       action="industry.video.frame"))
            event.data={**event.data,"receipt":models.uid()}
    kw=dict(box=(.67,.2,.82,.38)) if condition=='moved' else {}
    second=observe(190,**kw)
    assert second and first!=second
    current=alarms(wid)[second]
    assert previous!=current
    engine().dispose()
    feed=client.get(url+'/alerts').json()
    assert {i["id"] for i in feed["items"]}=={previous,current}
    assert all(i["alert"]["waiting"] for i in feed["items"])
    a,b=[client.get(url+"/tasks/"+i).json()["incident_evidence"] for i in (previous,current)]
    assert [i.get("frame") for i in a["items"] if i["triggered"]]==[first]
    assert [i.get("frame") for i in b["items"] if i["triggered"]]==[second]
    # A new case starts its own segment, even if an older receipt was unverifiable.
    third = observe(380, **kw)
    assert third and alarms(wid)[third] == current
    if condition == 'changed_proof':
        fourth = observe(570, **kw)
        assert fourth and alarms(wid)[fourth] == current


def test_late_delivery_replays_unbroken_track_in_capture_order(stream, monkeypatch):
    from tests import test_industry_video as station_module
    wid, observe = stream
    first = observe(0)
    run = station_module.process_workspace
    with monkeypatch.context() as hold:
        hold.setattr(station_module, 'process_workspace', lambda _: None)
        later = [observe(190), observe(380)]
    engine().dispose()
    run(wid)
    last = observe(570)
    linked = alarms(wid)
    assert set(linked) == {first, *later, last}
    assert len(set(linked.values())) == 1


def test_accepting_first_alarm_never_acknowledges_a_new_plume(stream, station, client):
    from tests.test_industry_tasks import _post
    wid, observe = stream
    _, url, current, _, _ = station
    first = observe(0)
    task = alarms(wid)[first]
    path = url + '/tasks/' + task
    row = client.get(path).json()
    duty = client if row['can_handle'] else current.staff
    signed = _post(duty, path, duty.get(path).json(), 'accept')
    assert signed['status'] == 'in_progress'
    shifted = observe(35, box=(.7, .1, .8, .2))
    engine().dispose()
    new = alarms(wid)[shifted]
    assert new != task
    item, = duty.get(url + '/alerts').json()['items']
    assert item['id'] == new and item['can_handle'] and item['alert']['waiting']
    assert duty.get(path).json()['status'] == 'in_progress'


def test_highest_score_replay_cannot_discard_fresh_alarm(stream,station,monkeypatch):
    wid,observe=stream
    previous=observe(0)
    _,_,current,change,_=station
    original=video_worker.capture
    def capture(*args):
        first=original(*args)[0]
        file=BytesIO()
        Image.new('RGB',(120,90),'orange').save(file,'JPEG')
        return [first,(now(),file.getvalue())]
    def predict(*args):
        return [dict(smoke_probability=score,secondary_score=.7,alarm=True,follow_up=True,
              follow_up_box=box,box=box,category="alert",reason="监测结果")
                for score,box in [(.95,[.1,.2,.3,.4]),(.87,[.7,.2,.8,.3])]]
    monkeypatch.setattr(video_worker,'capture',capture)
    monkeypatch.setattr(video_worker,'infer',predict)
    assert change('check').status_code==200
    assert video_worker.watch_once(wid)
    latest=current()["latest"]
    assert latest.get("signal") and latest["signal"]!=previous
    assert latest["score"]==.87
    process(wid)
    assert len(set(alarms(wid).values()))==2

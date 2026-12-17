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

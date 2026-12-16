"""Exercise the real observation and industry workers on disposable PostgreSQL only."""
from sqlalchemy import select
from sqlalchemy.orm import Session
import pytest

from generic_agents.db import engine
from generic_agents.industry_automation import IndustryAlarm, IndustryWork
from generic_agents.industry_worker import cycle, process_app
from generic_agents.models import Event
from generic_agents.workspace_observation_intake import SCHEMA, deliver_pending, reconcile_daily
from tests.test_industry_automation import smoke_app
from tests.test_industry_observation import _ingest, _sources
from tests.test_industry_preview import URL
from tests.test_industry_tasks import _post
from tests.test_setup_trial import _ok
from tests.test_vertical_slice import manifest, publish


def _camera(client, sensor):
    source = publish(client, manifest('source', name='image_scores', allowed_agent_roles=['perception'],
        description='图像识别结果', execution={'adapter':'upload'},
        specification={'source_type':'camera', 'timezone':'UTC'}))
    tool = publish(client, manifest('specialist_model', name='camera_score_rule',
        allowed_agent_roles=['perception'], description='核对烟雾分值',
        execution={'adapter':'builtin','handler':'numeric_rules'},
        specification={'rules':[{'id':'smoke', 'field':'smoke_probability','operator':'gt','threshold':0.5}]}))
    return {**sensor, 'source_id':source['id'], 'extractor_id':tool['id'], 'source':'camera',
            'metric':'smoke_probability', 'threshold':0.5}


def check_pair(client, score, level, field, expected):
    """A detector score is a fixture input. No external camera, device or human is contacted."""
    app = smoke_app(client)
    p, api, sensor, _ = _sources(client, app)
    camera = _camera(client, sensor)
    for binding in [sensor, camera]:
        assert _ok(client.put(api, json=binding))['available']
    queue = URL + '/' + app['id'] + '/tasks'
    def tasks():
        return _ok(client.get(queue))['items']
    def tick():
        return process_app(p.workspace_id, app['id'])
    video_id = _ingest(client, camera, {'smoke_probability':score}, scoped=True)
    camera_alarm = score >= 0.5
    assert len(tasks()) == int(camera_alarm)
    sensor_id = _ingest(client, sensor, {'smoke_concentration':level}, mode='manual', scoped=True)
    signals = {i for i, a in [(video_id, camera_alarm), (sensor_id, level >= 50)] if a}
    engine().dispose()
    assert not tick()
    items = tasks()
    with Session(engine()) as db:
        raised = set(db.scalars(select(IndustryAlarm.signal_id).where(IndustryAlarm.release_id == app['release_id'])))
        assert raised == signals
        for identity in (video_id, sensor_id):
            event = db.scalar(select(Event).where(Event.workspace_id == p.workspace_id,
                                                  Event.idempotency_key == 'data:' + identity))
            assert event.status == 'received' and event.attempts == 1
    if expected is None:
        assert not items and not signals
        return {'alarms':0, 'tasks':0}
    row, = items
    assert row['urgent']
    path = queue + '/' + row['id']
    def get():
        return _ok(client.get(path))
    def sign(stage, note, **fields):
        row = get()
        assert row['coordination']['stage'] == stage
        accepted = _post(client, path, row, 'accept')
        return _post(client, path, accepted, 'advance', note=note, **fields)
    sign('intake','已签收，核对告警。')
    sign('dispatch','安排现场核查。')
    assert tick()
    record = get()['history'][-1]
    assert record['findings'] == {'camera': 'alarm' if camera_alarm else 'unknown',
                                  'sensor': 'alarm' if level >= 50 else 'clear'}
    with Session(engine()) as db:
        work = db.scalar(select(IndustryWork).where(IndustryWork.task_id == row['id'],
                                                    IndustryWork.step_id == record['step_id']))
        assert set(work.receipt['observations']) == {video_id, sensor_id}
    sign('field', '现场发现烟雾。' if field == 'alarm' else '现场未见烟雾。', findings={'field':field})
    assert tick() and tick() and not tick()
    row = get()
    assert row['coordination']['stage'] == 'decide'
    assert row['history'][-2]['method'] == 'data_agent'
    assert row['history'][-1]['assessment']['status'] == expected
    evidence = get()['incident_evidence']
    sign('decide','已记录判断，按意见继续核查。', evidence_token=evidence['token'])
    engine().dispose()
    archived = get()
    assert archived['status'] == 'completed' and len(archived['history']) == 7
    assert len(tasks()) == 1
    return {'alarms':len(raised), 'tasks':len(items), 'advice':expected, 'steps':len(archived['history']),
            'findings':record['findings'], 'receipts':2, 'archived':True}


@pytest.mark.parametrize('score,level,field,expected', [
    (0.65, 75, 'alarm', '异常'),
    (0.08, 76, 'alarm', '待复核'),
    (0.77, 21, 'clear', '待复核'),
    (0.25, 20, 'clear', None),
])
def test_sensor_can_raise_a_missed_alarm_and_disagreement_requires_review(client, score, level, field, expected):
    check_pair(client, score, level, field, expected)


def test_daily_manual_and_automatic_readings_survive_reprocessing_without_reopening_old_events(client):
    app = smoke_app(client)
    p, api, sensor, _ = _sources(client, app)
    _ok(client.put(api, json=sensor))
    received = {_ingest(client, sensor, {'smoke_concentration':level}, age=86400, mode=mode)
                for level, mode in [(78,'automatic'),(24,'manual')]}
    deliver_pending(p.workspace_id)
    assert reconcile_daily(p.workspace_id) == 1
    deliver_pending(p.workspace_id)
    engine().dispose()
    cycle(p.workspace_id, daily=True)
    assert not _ok(client.get(URL+'/'+app['id']+'/tasks'))['items']
    with Session(engine()) as db:
        daily, = db.scalars(select(Event).where(Event.workspace_id==p.workspace_id,
                                                Event.data['schema'].as_string()==SCHEMA)).all()
        assert daily.status == 'received' and daily.attempts == 1
        assert daily.data['status']=='complete' and set(daily.data['processed_ids'])==received
        assert len(daily.data['records'])==2 and all(r['data_received'] for r in daily.data['records'])

"""PostgreSQL and API: publisher -> extractor -> authorized application."""
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents.contracts import digest
from generic_agents.db import engine
from generic_agents.industry_observation import list_smoke_signals, read_observations
from generic_agents.models import Capability, Job, Observation, now
from generic_agents.security import Principal
from generic_agents.worker import process_once
from tests.test_industry_preview import URL, _body
from tests.test_setup_trial import _ok
from tests.test_vertical_slice import manifest, publish


def _app(client):
    body = _body(client)
    names = next(iter(_ok(client.get('/api/setup/draft'))['configuration']['flows'].values()))['steps']
    member = next(iter(body['bindings'].values()))
    body.update(execution='agents', bindings={step['role']: member for step in names if step['agent'] == '人工确认'})
    return _ok(client.post(URL, json=body))


def _sources(client, app):
    api = URL + '/' + app['id'] + '/observation-grants'
    owner = _ok(client.get('/api/me'))
    p = Principal(owner['user_id'], owner['workspace_id'], 'admin', '')
    package = publish(client, manifest())
    subject = '北区二号林班'
    entity = _ok(client.post('/api/entities', json={'package_id': package['id'], 'entity_type': 'site',
        'external_id': subject, 'attributes': {'name': subject, 'temperature': 24}}))
    source = publish(client, manifest('source', name='canopy', allowed_agent_roles=['perception'],
        description='林下监测站', execution={'adapter': 'upload'},
        specification={'source_type': 'sensor', 'timezone': 'UTC'}))
    extractor = publish(client, manifest('specialist_model', name='smoke_reading', description='烟雾浓度识别',
        allowed_agent_roles=['perception'], execution={'adapter': 'builtin', 'handler': 'numeric_rules'},
        specification={'rules': [{'id': 'smoke', 'field': 'smoke_concentration', 'operator': 'gt', 'threshold': 50}]}))
    binding = dict(source_id=source['id'], extractor_id=extractor['id'], entity_id=entity['id'],
                   source='sensor', metric='smoke_concentration', threshold=50, max_age_seconds=300, bound=True, version=0)
    task = SimpleNamespace(business_key=app['businesses'][0]['key'], subject=subject, workspace_id=p.workspace_id, app_id=app['id'], release_id=app['release_id'])
    return p, api, binding, task


def _ingest(client, binding, values, *, age=1, mode='automatic', scoped=False):
    stamp = now() - timedelta(seconds=age)
    body = {key: binding[key] for key in ('source_id', 'extractor_id', 'entity_id')}
    body.update(attributes=values, startup_mode=mode, source_record_id=str(uuid4()), observed_at=stamp.isoformat(),
                business_day=stamp.date().isoformat())
    observation_id = _ok(client.post('/api/observations', json=body))['id']
    with Session(engine()) as db:
        job = db.scalar(select(Job.id).where(Job.data['observation_id'].as_string() == observation_id))
    if scoped:
        from generic_agents.industry_worker import cycle
        assert cycle(_ok(client.get('/api/me'))['workspace_id'], daily=True)
    else:
        assert process_once(job, deliver=False)
    with Session(engine()) as db:
        assert db.get(Observation, observation_id).status == 'processed'
    return observation_id


def test_receipt_grant_and_exact_object_survive_reload_and_revoke(client):
    app = _app(client)
    p, api, grant, task = _sources(client, app)
    choices = _ok(client.get(api))
    assert choices['entities'] == [{'id': grant['entity_id'], 'name': task.subject}]
    assert choices['sources'] == [{'id': grant['source_id'], 'name': '林下监测站'}]
    assert choices['extractors'] == [{'id': grant['extractor_id'], 'name': '烟雾浓度识别'}]
    assert not choices['grants']
    _ingest(client, grant, {'smoke_concentration': 85}, age=10)
    with Session(engine()) as db:
        assert not list_smoke_signals(db, p, app)
        assert not read_observations(db, p, app, task)
    active = _ok(client.put(api, json=grant))
    assert active['version'] == 1 and active['available']
    assert client.put(api, json=grant).status_code == 409
    with Session(engine()) as db:
        assert not list_smoke_signals(db, p, app)  # enabling does not notify on past measurements
    identity = _ingest(client, grant, {'smoke_concentration': 70}, mode='manual')
    engine().dispose()
    with Session(engine()) as db:
        views = read_observations(db, p, app, task)
        assert len(views) == 1 and views[0]['verdict'] == 'alarm'
        assert views[0]['signal_id'] == identity and views[0]['entity_id'] == grant['entity_id']
        assert views[0]['subject'] == task.subject and '烟雾浓度' in views[0]['summary']
        assert list_smoke_signals(db, p, app) == views
        assert read_observations(db, p, app, task, since=now()) == []
        assert not list_smoke_signals(db, p, {**app, 'release_id': str(uuid4())})
        for field in ('app_id', 'subject', 'release_id', 'workspace_id'):
            assert not read_observations(db, p, app, SimpleNamespace(**{**vars(task), field: str(uuid4())}))
    _ok(client.put(api, json={**grant, 'bound': False, 'version': 1}))
    with Session(engine()) as db:
        assert not read_observations(db, p, app, task)
        assert not list_smoke_signals(db, p, app)


def test_only_verified_recent_smoke_can_notify(client):
    app = _app(client)
    p, api, grant, task = _sources(client, app)
    for bad in ({'source': 'satellite'}, {'source_id': str(uuid4())}, {'threshold': 0},
                {'metric': 'smoke_probability', 'threshold': 2}, {'metric': 'smoke_detected'}):
        assert client.put(api, json={**grant, **bad}).status_code in (404, 409, 422)
    _ok(client.put(api, json=grant))
    _ingest(client, grant, {'smoke_concentration': 80}, age=600)
    _ingest(client, grant, {'smoke_concentration': 80}, mode='historical')
    _ingest(client, grant, {'smoke_concentration': 80, 'simulation': True})
    _ingest(client, grant, {'smoke_concentration': 80, 'public': True})
    _ingest(client, grant, {'anomaly': True, 'temperature': 101})
    identity = _ingest(client, grant, {'smoke_concentration': 80})
    with Session(engine()) as db:
        rejected = db.get(Observation, identity)
        inputs = {'extracted': rejected.data['extracted'], 'evidence_ids': [],
                  'invocation_id': rejected.data['invocation_id']}
        rejected.data = {**rejected.data, 'human_verification': {'decision': 'rejected', 'input_hash': digest(inputs)}}
        db.commit()
        assert list_smoke_signals(db, p, app) == []
    identity = _ingest(client, grant, {'smoke_concentration': 90})
    with Session(engine()) as db:
        assert len(list_smoke_signals(db, p, app)) == 1
        record = db.get(Observation, identity)
        record.data = {**record.data, 'extracted': {'attributes': {'smoke_concentration': 120}}}
        db.commit()
        assert not list_smoke_signals(db, p, app)
    _ingest(client, grant, {'smoke_concentration': 22})
    with Session(engine()) as db:
        assert read_observations(db, p, app, task)[0]['verdict'] == 'clear'
        source = db.get(Capability, grant['source_id'])
        source.version += 1
        db.commit()
        assert not read_observations(db, p, app, task)
    assert not _ok(client.get(api))['grants'][0]['available']
    _ok(client.put(api, json={**grant, 'version': 1, 'bound': False}))


def test_processed_smoke_routes_once_and_agent_carries_the_original_receipt(client):
    from generic_agents.industry_automation import IndustryAlarm, IndustryWork
    from generic_agents.industry_worker import process_app
    from tests.test_industry_automation import smoke_app
    from tests.test_industry_tasks import _post

    app = smoke_app(client)
    p, api, grant, task = _sources(client, app)
    queue = URL + '/' + app['id'] + '/tasks'
    tick = lambda: process_app(p.workspace_id, app['id'])
    _ok(client.put(api, json={**grant, 'metric': 'anomaly', 'threshold': None}))
    _ingest(client, grant, {'anomaly': True, 'smoke_concentration': 95})
    with Session(engine()) as db:
        assert not read_observations(db, p, app, task)
    assert not tick()
    assert _ok(client.get(queue))['items'] == []
    _ok(client.put(api, json={**grant, 'version': 1}))
    original = _ingest(client, grant, {'smoke_concentration': 75})
    assert tick()
    engine().dispose()
    assert not tick()
    row, = _ok(client.get(queue))['items']
    assert row['urgent'] and row['subject'] == task.subject and '疑似烟雾' in row['title']
    path = queue + '/' + row['id']
    row = _ok(client.get(path))
    for stage in ('intake', 'dispatch'):
        assert row['coordination']['stage'] == stage
        accepted = _post(client, path, row, 'accept')
        _post(client, path, accepted, 'advance', note='已通知值班岗，安排核实现场。')
        row = _ok(client.get(path))
    assert row['coordination']['stage'] == 'observe'
    assert tick()
    engine().dispose()
    row = _ok(client.get(path))
    assert row['coordination']['stage'] == 'field'
    reading = row['history'][-1]
    assert reading['agent'] == '多模感知智能体'
    assert reading['findings'] == {'sensor': 'alarm'} and '75' in reading['note']
    with Session(engine()) as db:
        assert db.scalar(select(IndustryAlarm.signal_id).where(IndustryAlarm.task_id == row['id'])) == original
        work = db.scalar(select(IndustryWork).where(IndustryWork.task_id == row['id'],
                                                  IndustryWork.step_id == reading['step_id']))
        assert work.receipt['observations'] == [original]
    accepted = _post(client,path,row,'accept')
    _post(client,path,accepted,'advance',note='查看现场后未发现烟雾。',findings={'field':'clear'})
    assert tick() and tick() and not tick()
    row = _ok(client.get(path))
    assert row['history'][-2]['method']=='data_agent',row.get('automation')
    assert row['coordination']['stage']=='decide' and '待复核' in row['history'][-1]['note']
    row = _post(client,path,row,'accept')
    evidence = _ok(client.get(path))['incident_evidence']
    assert evidence['conflict']
    row = _post(client,path,row,'advance',note='负责人决定进一步排查传感器。',evidence_token=evidence['token'])
    assert row['status']=='completed'


def test_smoke_metric_is_typed_and_automation_pause_applies_to_evidence(client):
    app = _app(client)
    p, api, grant, task = _sources(client, app)
    enable = URL + '/' + app['id'] + '/automation'
    _ok(client.put(api, json={**grant, 'metric': 'smoke_detected', 'threshold': None}))
    _ingest(client, grant, {'smoke_detected': 'true'})
    _ingest(client, grant, {'smoke_detected': 1})
    one = _ingest(client, grant, {'smoke_detected': True})
    with Session(engine()) as db:
        assert [item['signal_id'] for item in list_smoke_signals(db, p, app)] == [one]
    _ok(client.post(enable, json={'enabled': False, 'revision': 1}))
    with Session(engine()) as db:
        assert not read_observations(db, p, app, task)
        assert not list_smoke_signals(db, p, app)
    _ok(client.post(enable, json={'enabled': True, 'revision': 2}))
    _ok(client.put(api, json={**grant, 'metric': 'smoke_probability', 'threshold': 0.9, 'version': 1}))
    _ingest(client, grant, {'smoke_probability': '0.95'})
    _ingest(client, grant, {'smoke_probability': 1.2})
    _ingest(client, grant, {'smoke_probability': 0.8})
    boundary = _ingest(client, grant, {'smoke_probability': 0.9})
    with Session(engine()) as db:
        assert [item['signal_id'] for item in list_smoke_signals(db, p, app)] == [boundary]


def test_scoped_worker_groups_repeated_signals_and_preserves_sources(client):
    from generic_agents.industry_automation import IndustryAlarm
    from tests.test_industry_automation import smoke_app
    app = smoke_app(client)
    p, api, grant, task = _sources(client,app)
    _ok(client.put(api,json=grant))
    received = {_ingest(client,grant,{'smoke_concentration':level},scoped=True,mode=mode)
                for mode,level in [('manual',90),('automatic',85)]}
    item, = _ok(client.get(URL+'/'+app['id']+'/tasks'))['items']
    assert item['urgent'] and item['subject']==task.subject
    with Session(engine()) as db:
        assert set(db.scalars(select(IndustryAlarm.signal_id).where(IndustryAlarm.task_id==item['id'])))==received
    assert _ok(client.get(URL+'/'+app['id']+'/automation'))['automatic_alerts']==1


def test_later_alarm_cannot_hide_under_a_clear_decision(client):
    from generic_agents.industry_worker import process_app
    from tests.test_industry_automation import smoke_app
    from tests.test_industry_tasks import _post
    app = smoke_app(client)
    p, api, grant, _ = _sources(client,app)
    queue = URL+'/'+app['id']+'/tasks'
    tick = lambda:process_app(p.workspace_id,app['id'])
    _ok(client.put(api,json=grant))
    _ingest(client,grant,{'smoke_concentration':83},age=20)
    assert tick()
    original, = _ok(client.get(queue))['items']
    path = queue+'/'+original['id']
    _ingest(client,grant,{'smoke_concentration':8},age=10)
    for _ in range(2):
        row = _post(client,path,_ok(client.get(path)),'accept')
        _post(client,path,row,'advance',note='已安排核查')
    assert tick()
    row = _ok(client.get(path))
    assert row['history'][-1]['findings']=={'sensor':'clear'}
    row = _post(client,path,row,'accept')
    _post(client,path,row,'advance',findings={'field':'clear'},note='现场未见异常')
    assert tick()
    _ingest(client,grant,{'smoke_concentration':92},age=1)
    assert tick()
    row = _ok(client.get(path))
    assert row['history'][-1]['assessment']['status']=='待复核'
    assert '待复核' in row['coordination']['advice'] and '未见异常' not in row['coordination']['advice']
    assert len(_ok(client.get(queue))['items'])==2
    row = _post(client,path,row,'accept')
    evidence = _ok(client.get(path))['incident_evidence']
    assert evidence['conflict']
    _post(client,path,row,'advance',note='保留最新告警继续复查',evidence_token=evidence['token'])
    assert '待复核' in _ok(client.get(path))['coordination']['advice']

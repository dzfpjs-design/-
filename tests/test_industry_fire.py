"""Exercise the signed human handoffs in a published application with two accounts."""
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from generic_agents.api import app
from generic_agents.db import engine
from generic_agents.industry_worker import process_app
from tests.test_forest_agent_journeys import _publish
from tests.test_industry_observation import _ingest, _sources
from tests.test_industry_preview import URL
from tests.test_industry_tasks import _command, _operator, _post
from tests.test_setup_trial import _ok


@pytest.fixture
def watch(client, account):
    with TestClient(app) as staff:
        user, _, _ = _operator(staff, account[2])
        release = _publish(client, user)
        p, url, grant, _ = _sources(client, release)
        _ok(client.put(url, json=grant))
        queue = URL+'/'+release['id']+'/tasks'
        def tick():
            return process_app(p.workspace_id, release['id'])
        for value in (81, 84):
            _ingest(client, grant, {'smoke_concentration':value})
            assert tick()
        item, = _ok(client.get(queue))['items']
        assert item['urgent']
        path = queue+'/'+item['id']

        def sign(route=path):
            row = _ok(client.get(route))
            actor = client if row['can_handle'] else staff
            if row['status'] == 'pending':
                _post(actor, route, row, 'accept')
            return actor, _ok(actor.get(route))

        def submit(note, route=path, **data):
            actor, row = sign(route)
            if (row.get('object_record') or {}).get('origin_token'):
                data['origin_token'] = row['object_record']['origin_token']
            if (row.get('coordination',{}).get('stage') == 'decide'
                    or row.get('incident_evidence',{}).get('fire')):
                data['evidence_token'] = row['incident_evidence']['token']
            return _post(actor, route, row, 'advance', note=note, **data)
        submit('收到报警')
        submit('安排核查')
        assert tick()
        yield path, sign, submit, tick


def test_recheck_without_replaying_jobs_or_archiving_a_pending_ignition(watch, monkeypatch):
    path, sign, submit, tick = watch
    submit('林场北边被遮挡', findings={'field':'unknown'})
    assert tick() and tick()
    actor, row = sign()
    token = row['incident_evidence']['token']
    for choice in (None, 'exclude', 'finish'):
        cmd = _command(row,'advance',note='已读',evidence_token=token,fire_action=choice)
        assert actor.post(path,json=cmd).status_code == 409
    cmd = _command(row,'advance',note='请到北坡复查',fire_action='recheck',evidence_token=token)
    first = _ok(actor.post(path,json=cmd))
    assert first['status']=='pending' and first['alert']['waiting']
    assert _ok(actor.post(path,json=cmd))['version'] == first['version']
    assert actor.post(path,json={**cmd,'request_id':str(uuid4())}).status_code==403
    from datetime import datetime
    from generic_agents import industry_worker, industry_incidents
    with monkeypatch.context() as clock:
        for module in (industry_worker, industry_incidents):
            clock.setattr(module, 'now', lambda:datetime.fromisoformat(first['alert']['deadline_at']))
        assert tick()
        assert not tick()
    assert _ok(actor.get(path))['alert']['escalated']
    other, assignment = sign()
    assert assignment['incident_evidence']['fire']['reason']=='请到北坡复查'
    assert other is not actor
    for token in (None, '0'*64):
        command = _command(assignment,'advance',note='复查',findings={'field':'clear'},evidence_token=token)
        assert other.post(path,json=command).status_code==409
    submit('核对现场及时间，晨雾已散', findings={'field':'clear'})
    engine().dispose()
    _, reviewed = sign()
    assert not reviewed['alert']['escalated']
    assert reviewed['incident_evidence']['fire']['choices'][0]=='exclude'
    submit('复查确认晨雾，未发现异常',fire_action='exclude')
    archived = _ok(actor.get(path))
    assert archived['status']=='completed' and not archived['incident_evidence']['changed']
    assert [s['findings']['field'] for s in archived['history'] if 'field' in s.get('findings',{})]==['unknown','clear']
    assert not tick()


@pytest.mark.parametrize('upgrade',[False,True])
def test_response_remains_open_through_field_confirmation(watch, client, upgrade):
    path, sign, submit, tick = watch
    submit('北侧异常\n道路：已核实可通行', findings={'field':'alarm'})
    assert tick() and tick()
    actor, row = sign()
    assert row['incident_evidence']['fire']['choices'][0]=='respond'
    token=row['incident_evidence']['token']
    target = row['release_id']
    if upgrade:
        from tests.test_industry_task_versions import _update
        current = _ok(client.get(path.split('/tasks/')[0]))
        next_app = _ok(_update(client, current))
        target = next_app['release_id']
        assert target != row['release_id']
        stale = _command(row,'advance',note='旧版请求',evidence_token=token,fire_action='respond')
        assert actor.post(path,json=stale).status_code==409
        actor, row = sign()
        token = row['incident_evidence']['token']
    cmd=_command(row, 'advance',note='值班人员协调处置',evidence_token=token,fire_action='respond')
    for _ in range(2):
        assert _ok(actor.post(path,json=cmd))['status']=='in_progress'
    engine().dispose()
    _, incident = sign()
    child, = incident['children']
    assert incident['incident_evidence']['fire']['response_id']==child['id']
    for action in ('finish','respond','exclude'):
        cmd=_command(incident,'advance',note='已复核',fire_action=action,evidence_token=incident['incident_evidence']['token'])
        assert actor.post(path,json=cmd).status_code==409
    route=path.rsplit('/',1)[0]+'/'+child['id']
    assert tick()
    response = _ok(actor.get(route))
    assert response['parent']['id']==row['id'] and response['urgent']
    assert response['release_id']==target
    report=response['history'][0]['answers']
    assert report['fire_state']=='待核实' and report['exposure']=='尚不清楚'
    assert tick()
    submit('核对资源',route,answers=dict(road='受阻',water='已核实可用',crew='3',gear='已核实可用'))
    assert tick() and tick()
    submit('现场复核',route,answers=dict(feedback_at=report['reported_at'],progress='复核已排除',
        resources_used='就近人员核实',command='已核实为低云'))
    assert tick()
    submit('安排复查',route,answers=dict(safety='已确认安全',response_action='排除后留档',handover='北坡复查'))
    assert 'finish' not in sign()[1]['incident_evidence']['fire']['choices']
    submit('核实北坡现场',fire_action='recheck')
    submit('北坡复核无异常',findings={'field':'clear'})
    assert sign()[1]['incident_evidence']['fire']['choices'][0]=='finish'
    submit('已核对处置回执和人员状态',fire_action='finish')
    engine().dispose()
    done = _ok(actor.get(path))
    assert done['status']=='completed' and done['history'][-1]['fire_action']=='finish'
    assert done['children'][0]['stage']=='已归档'
    assert not done['incident_evidence']['changed']
    assert '已完成应急处置' in done['coordination']['advice']
    assert '已复核' in done['incident_evidence']['message']


def test_camera_score_keeps_its_image_private_bound_and_replay_safe(client, account):
    from io import BytesIO
    from PIL import Image
    from sqlalchemy import select
    from sqlalchemy.orm import Session
    from generic_agents.models import Job, now
    from generic_agents.worker import process_once
    from tests.test_industry_multisource import _camera

    with TestClient(app) as staff:
        operator, _, _ = _operator(staff, account[2])
        release = _publish(client, operator)
        p, url, sensor, _ = _sources(client, release)
        camera = _camera(client, sensor)
        _ok(client.put(url, json=camera))
        data = BytesIO()
        Image.new('RGB', (120,90), 'green').save(data, 'PNG')
        upload = _ok(client.post('/api/evidence', content=data.getvalue(), headers={'content-type':'image/png'}))
        report = {k:camera[k] for k in ['source_id','entity_id','extractor_id']}
        report.update(release_id=release['release_id'],observed_at=now().isoformat(),smoke_probability=0.77,
                      startup_mode='manual',request_id=str(uuid4()),evidence_id=upload['id'],sha256=upload['sha256'])
        root = URL+'/'+release['id']
        endpoint = root+'/camera-reports'
        assert staff.post(endpoint,json=report).status_code==403
        assert client.post(endpoint,json={**report,'sha256':'a'*64}).status_code==409
        assert client.post(endpoint,json={**report,'release_id':str(uuid4())}).status_code==409
        oid = _ok(client.post(endpoint,json=report))['id']
        assert _ok(client.post(endpoint,json=report))['id']==oid
        assert client.post(endpoint,json={**report,'smoke_probability':.2}).status_code==409
        again = _ok(client.post('/api/evidence', content=data.getvalue(), headers={'content-type':'image/png'}))
        for evidence in [upload, again]:
            changed={**report,'request_id':str(uuid4()),'evidence_id':evidence['id']}
            assert client.post(endpoint,json=changed).status_code==409
        with Session(engine()) as db:
            job, = db.scalars(select(Job.id).where(Job.data['observation_id'].as_string()==oid))
        assert process_once(job, deliver=False)
        assert process_app(p.workspace_id, release['id'])
        task, = _ok(client.get(root+'/tasks'))['items']
        path = root+'/tasks/'+task['id']
        receipt, = _ok(staff.get(path))['incident_evidence']['items']
        assert receipt['frame']==oid and receipt['triggered']
        picture = path+'/frames/'+oid
        engine().dispose()
        r=staff.get(picture)
        assert r.status_code==200 and r.content==data.getvalue()
        assert 'no-store' in r.headers['cache-control']
        assert client.get(path+'/frames/'+str(uuid4())).status_code==404
        _ok(client.put(url,json={**camera,'version':1,'bound':False}))
        assert not _ok(staff.get(path))['incident_evidence']['items']
        assert staff.get(picture).status_code==404
        assert client.post(endpoint,json=report).status_code==409

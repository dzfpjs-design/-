"""Isolated machine-to-platform contract. No physical controllers or network I/O."""
import hashlib
import json
import secrets
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from generic_agents.api import app
from generic_agents.db import engine
from tests.test_industry_automation import smoke_app
from tests.test_industry_preview import URL
from tests.test_industry_tasks import _command, _post
from tests.test_industry_observation import _sources, _ingest
from tests.test_setup_trial import _ok


@pytest.fixture
def site(client, tmp_path, monkeypatch, request):
    publish_app = getattr(request, 'param', smoke_app)
    release = publish_app(client)
    workspace = _ok(client.get('/api/me'))['workspace_id']
    token = secrets.token_urlsafe(32)
    gateway = dict(service_id=str(uuid4()), workspace_id=workspace,
                   app_id=release['id'], release_id=release['release_id'],
                   device_id='DOCK-1', name='北岗机场',
                   token_sha256=hashlib.sha256(token.encode()).hexdigest())
    config = tmp_path / 'catalogue.json'
    config.write_text(json.dumps(dict(version=1, services=[gateway])))
    config.chmod(0o600)
    monkeypatch.setenv('GA_AIRCRAFT_GATEWAYS_FILE', str(config))
    root = URL+'/'+release['id']
    manage = root+'/aircraft-gateway'
    issue = dict(request_id=str(uuid4()), revision=0, enabled=True,
                 service_id=gateway['service_id'], release_id=release['release_id'])
    service = '/api/industry-aircraft/'+gateway['service_id']
    _, grants, binding, obj = _sources(client, release)
    _ok(client.put(grants, json=binding))
    _ingest(client, binding, {'smoke_concentration': 88}, scoped=True)
    row, = _ok(client.get(root+'/tasks'))['items']
    assert row['urgent'] and row['subject']==obj.subject
    path = root+'/tasks/'+row['id']
    row = _post(client, path, _ok(client.get(path)), 'accept')
    row = _post(client, path, row, 'advance', note='确认接收告警，准备核查')
    row = _post(client, path, row, 'accept')
    with TestClient(app, base_url='https://testserver',
                    headers={'Authorization': 'Bearer ' + token}) as machine:
        yield machine, path, manage, issue, service, config


def test_claim_once_then_revoke_and_reconcile_after_reload(client, site):
    machine, path, manage, issue, service, config = site
    status = path+'/aircraft'
    receive, report = service+'/receive', service+'/receipt'
    assert not _ok(client.get(status))['available']
    assert machine.post(receive).status_code == 403
    assert _ok(client.get(manage))['options'] == [{'id':issue['service_id'], 'name':'北岗机场'}]
    assert _ok(client.post(manage, json=issue))['status']=='offline'
    assert _ok(client.post(manage, json=issue))['revision']==1
    assert client.post(receive).status_code == 401
    assert not _ok(client.get(status))['available']
    assert _ok(machine.post(receive)) == {'kind':'idle'}
    ready = _ok(client.get(status))
    assert ready['actions']==['plan'] and ready['supplement']['choice']=='aircraft'
    plan = _command(_ok(client.get(path)), 'plan')
    assert _ok(client.post(status, json=plan))['status']=='queued'
    record = _ok(machine.post(receive))
    assert record['kind']=='command' and record['action']=='plan'
    assert record['request_id']==plan['request_id'] and record['subject']=='北区二号林班'
    engine().dispose()
    assert _ok(client.post(status, json=plan))['status']=='claimed'
    assert _ok(machine.post(receive))['kind']=='reconcile'
    receipt = dict(request_id=plan['request_id'], device_id='DOCK-1', task_id=record['task_id'],
        route_digest='1'*64, status='planned', evidence_digest='2'*64,
        plan=dict(duration_seconds=300, distance_m=1200, observation_seconds=60))
    assert machine.post(report, json=dict(receipt,device_id='OTHER')).status_code == 409
    assert machine.post(report, json=dict(receipt,task_id=str(uuid4()))).status_code == 409
    assert client.post(report, json=receipt).status_code == 401
    assert _ok(machine.post(report, json=receipt))['saved']
    assert _ok(machine.post(report, json=receipt))['saved']
    assert _ok(client.get(status))['actions']==['start','finish']
    start = _command(_ok(client.get(path)), 'start')
    assert _ok(client.post(status, json=start))['status']=='queued'
    pickup = _ok(machine.post(receive))
    assert pickup['action']=='start' and pickup['route_digest']==receipt['route_digest']
    assert 'action' not in _ok(machine.post(receive))
    flying = dict(receipt, status='flying', request_id=start['request_id'], plan=None, evidence_digest='3'*64)
    assert machine.post(report,json=dict(flying,route_digest='4'*64)).status_code==409
    assert _ok(machine.post(report,json=flying))['saved']
    assert _ok(client.get(status))['actions']==['return']
    revoke = dict(request_id=str(uuid4()), revision=1, enabled=False, release_id=issue['release_id'])
    assert _ok(client.post(manage, json=revoke))['status']=='waiting'
    assert not _ok(client.get(status))['available']
    row = _ok(client.get(path))
    assert client.post(status, json=_command(row,'return')).status_code==503
    _post(client, path, row, 'advance', note='请现场人员核查并由设备端确认安全降落', continue_field=True)
    engine().dispose()
    assert 'action' not in _ok(machine.post(receive))
    ended = dict(flying, status='ended', evidence_digest='5'*64)
    assert machine.post(report, json=ended).status_code==409
    assert _ok(machine.post(report,json=dict(ended,grounded=True)))['saved']
    engine().dispose()
    assert machine.post(receive).status_code==403
    assert _ok(client.get(manage))['status']=='inactive'
    _ok(client.post(status+'/reconcile', json={}))


def test_isolated_configuration_and_atomic_claim(client, account, site):
    from concurrent.futures import ThreadPoolExecutor

    from tests.test_industry_tasks import _operator
    machine, path, manage, issue, service, config = site
    status, receive = path+'/aircraft', service+'/receive'
    with TestClient(app) as other:
        _, _, foreign = _operator(other, account[2])
        assert other.post(manage,json=issue).status_code==403
        assert other.get(manage, headers={'X-Workspace-ID':foreign}).status_code==404
    config.chmod(0o644)
    assert not _ok(client.get(manage))['options']
    assert client.post(manage,json=issue).status_code==409
    config.chmod(0o600)
    assert _ok(client.post(manage,json=issue))['enabled']
    assert machine.post(receive,headers={'Origin':'https://testserver'}).status_code==401
    assert machine.post(receive,headers={'Authorization':'Bearer '+secrets.token_urlsafe(32)}).status_code==401
    assert _ok(machine.post(receive))['kind']=='idle'
    plan = _command(_ok(client.get(path)), 'plan')
    _ok(client.post(status, json=plan))
    with ThreadPoolExecutor(2) as pool:
        first, second = list(pool.map(lambda _: _ok(machine.post(receive)), [1,2]))
    assert sorted([first['kind'],second['kind']])==['command','reconcile']
    assert sum('action' in item for item in (first,second))==1
    config.unlink()
    assert machine.post(receive).status_code==401
    assert not _ok(client.get(status))['available']
    assert _ok(client.get(manage))['status']=='unavailable'


@pytest.mark.parametrize('reason', ['timeout','disconnect','revoke','automation'])
def test_undelivered_order_cannot_replay(client, site, reason):
    from datetime import timedelta

    from sqlalchemy import select
    from sqlalchemy.orm import Session
    from generic_agents.industry_aircraft_gateway import IndustryAircraftOrder, IndustryAircraftLink
    machine, path, manage, issue, service, _ = site
    status, receive, report = path+'/aircraft', service+'/receive',service+'/receipt'
    _ok(client.post(manage,json=issue))
    _ok(machine.post(receive))
    plan = _command(_ok(client.get(path)), 'plan')
    _ok(client.post(status, json=plan))
    if reason == 'revoke':
        revoke = dict(request_id=str(uuid4()), revision=1, enabled=False, release_id=issue['release_id'])
        _ok(client.post(manage, json=revoke))
        assert client.post(manage, json=dict(issue,revision=2,request_id=str(uuid4()))).status_code==409
    elif reason == 'automation':
        automation = manage.rsplit('/',1)[0]+'/automation'
        _ok(client.post(automation, json={'enabled':False,'revision':1}))
        _ok(client.post(automation, json={'enabled':True,'revision':2}))
    else:
        with Session(engine()) as db:
            order = db.scalar(select(IndustryAircraftOrder).filter_by(request_id=plan['request_id']))
            if reason == 'timeout':
                order.updated_at -= timedelta(seconds=40)
            else:
                db.get(IndustryAircraftLink,order.link_id).last_seen -= timedelta(seconds=60)
            db.commit()
    engine().dispose()
    for _ in range(2):
        claimed = _ok(machine.post(receive))
        assert claimed['kind']=='reconcile' and 'action' not in claimed
    ack = dict(request_id=plan['request_id'], device_id='DOCK-1', task_id=claimed['task_id'],
        grounded=True, status='ended', evidence_digest='b'*64)
    assert _ok(machine.post(report,json=ack))['saved']
    assert _ok(client.get(status))['status']=='ended'
    assert client.post(status,json=_command(_ok(client.get(path)), 'plan')).status_code==409


def test_flight_receipts_advance_only_at_the_right_step(client, site):
    machine, path, manage, issue, service, _ = site
    _ok(client.post(manage,json=issue))
    _ok(machine.post(service+'/receive'))
    status = path+'/aircraft'
    for act, outcome in [('plan','planned'),('start','flying'),('return','landed'),('finish','ended')]:
        row = _ok(client.get(path))
        assert row['coordination']['stage']=='dispatch'
        _ok(client.post(status,json=_command(row,act)))
        command = _ok(machine.post(service+'/receive'))
        assert command['kind']=='command' and command['action']==act
        ack = dict(request_id=command['request_id'], task_id=row['id'], device_id=command['device_id'],
                   grounded=outcome in {'landed','ended'}, status=outcome, route_digest='a'*64,
                   evidence_digest=secrets.token_hex(32))
        if act=='plan':
            ack['plan']=dict(duration_seconds=100, distance_m=240, observation_seconds=20)
        if outcome=='landed':
            ack['finding']='alarm'
        assert _ok(machine.post(service+'/receipt',json=ack))['saved']
        engine().dispose()
        assert _ok(client.get(status))['status']==outcome
    assert _ok(client.get(status))['observation']=='发现异常，请核实现场。'
    assert _ok(client.get(path))['coordination']['stage']=='dispatch'
    assert _ok(client.get(manage))['pending'] is None

@pytest.mark.parametrize('detached', [False, True])
def test_departed_dispatcher_can_only_transfer_after_terminal_receipt(client, site, detached):
    from tests.test_industry_handover import _role
    from tests.test_industry_tasks import _operator

    machine, path, manage, issue, service, _ = site
    status, base = path+'/aircraft', path.split('/tasks/')[0]
    former = _ok(client.get('/api/me'))
    workspace = former['workspace_id']
    _ok(client.post(manage, json=issue))
    _ok(machine.post(service+'/receive'))
    row = _ok(client.get(path))
    plan = _command(row, 'plan')
    _ok(client.post(status, json=plan))
    delivery = _ok(machine.post(service+'/receive'))
    assert delivery['kind']=='command'
    if detached:
        _post(client, path, _ok(client.get(path)), 'advance', note='先派人员核实', continue_field=True)
    grants = base+'/observation-grants'
    entry, = _ok(client.get(grants))['grants']
    body = {k:v for k,v in entry.items() if k not in ('subject','available')}
    _ok(client.put(grants, json={**body,'bound':False}))

    with TestClient(app) as relief:
        replacement, _, _ = _operator(relief, workspace)
        _role(workspace, replacement, 'admin')
        _role(workspace, former['user_id'], 'viewer')
        transfer = base+'/handovers'
        assert _ok(relief.get(transfer))['blockers'] == ['飞行服务']
        _ok(relief.post(manage, json=dict(request_id=str(uuid4()), revision=1,
            enabled=False, release_id=issue['release_id'])))
        def hand_over():
            duties = _ok(relief.get(transfer))['duties']
            duty = next(d for d in duties if d['open']) if any(d['open'] for d in duties) else duties[0]
            return relief.post(transfer, json=dict(role=duty['role'], token=duty['token'],
                to=replacement, request_id=str(uuid4()), reason='值班人员离岗'))
        assert hand_over().status_code==409
        if detached:
            assert relief.post(status+'/reconcile', json={}).status_code in (409,503)
        _ok(machine.post(service+'/receipt',json=dict(request_id=plan['request_id'],
            device_id='DOCK-1', task_id=delivery['task_id'], grounded=True,
            status='ended', evidence_digest='b'*64)))
        engine().dispose()
        if detached:
            assert not _ok(relief.post(status+'/reconcile', json={}))['pending']
        for _ in _ok(relief.get(transfer))['duties']:
            _ok(hand_over())
        assert not _ok(relief.get(transfer))['duties']
        assert client.get(path).status_code==403
        if not detached:
            current = _post(relief, path, _ok(relief.get(path)), 'accept')
            check = _ok(relief.get(status))
            assert check['status']=='ended' and not check['actions']
            assert relief.post(status,json=_command(current,'plan')).status_code in (409,503)
            signed = _post(relief, path, current, 'advance', note='已核对原任务结束回执')
            assert not signed.get('aircraft_review')
        assert machine.post(service+'/receive').status_code==403

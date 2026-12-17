"""Shared emergency scheduling uses the real signed forms and central task lock."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import industry_preview
from generic_agents.api import app
from generic_agents.db import engine
from generic_agents.forest_catalog import form_binding
from generic_agents.forest_operations import PACK
from generic_agents.forest_response import PACK as RESPONSE
from generic_agents.industry_dispatch import IndustryDispatch, _local
from tests.test_industry_booking import Work
from tests.test_industry_preview import URL, _body
from tests.test_industry_tasks import _create, _operator, _post
from tests.test_setup_trial import _ok


@pytest.fixture
def scheduling(client, monkeypatch, account):
    """Manual signers for the forms to exercise scheduling independently of model runs."""
    with TestClient(app) as operator:
        actor, name, foreign = _operator(operator, account[2])
        body = _body(client)
        # The member list is not ordered by duty. Assign the storekeeper explicitly.
        body['bindings'] = dict.fromkeys(body['bindings'], _ok(client.get('/api/me'))['user_id'])
        original = industry_preview._snapshot

        def synthetic(db, p, request):
            snapshot = original(db, p, request.model_copy(update={'execution':'manual','bindings':body['bindings']}))
            snapshot['schema'] = industry_preview._AGENT_SCHEMA
            owner = next(iter(snapshot['roles'].values()))
            flows = []
            for code, spec in {**PACK, 'response': RESPONSE['response']}.items():
                steps = [dict(step, id=f's{i}', candidateKey=f'forest_{code}_{i}')
                         for i, step in enumerate(spec['steps'])]
                signed = [dict(s, role='调度员' if code == 'response' else '库管员', agent='人工确认')
                          for s in steps]
                flows.append(dict(spec, key=code, steps=industry_preview._manual_steps(signed),
                                  **form_binding({'steps':steps})))
            snapshot.update(businesses=flows, roles={'库管员':owner, '调度员':dict(user_id=actor, username=name)})
            return snapshot

        monkeypatch.setattr(industry_preview, '_snapshot', synthetic)
        instance = _ok(client.post(URL, json={**body, 'execution':'agents', 'bindings':{**body['bindings'], '调度员':actor}}))
        base = URL + '/' + instance['id'] + '/tasks'
        start = _local() + timedelta(days=2)
        period = dict(start_at=start.isoformat(timespec='minutes'),
                      end_at=(start + timedelta(hours=2)).isoformat(timespec='minutes'))
        emergency = _ok(operator.post(base, json=_create('response', title='东岭应急核查')))
        path = base + '/' + emergency['id']
        _post(operator, path, emergency, 'accept')
        yield base, path + '/dispatch', operator, period, foreign


def _allocation(operator, route, period, number, action, crew='巡查二班'):
    options = _ok(operator.post(route+'/check', json=dict(start=period['start_at'], end=period['end_at'], crew=crew)))
    target = next(o for o in options['choices'] if o['equipment_id']==number)
    return dict(action=action, request_id=str(uuid4()), crew=crew, reason='核查车辆调度',
                equipment_id=number, plan=target['plan'], **period)


def _command(record, action):
    return dict(action=action, dispatch_id=record['id'], request_id=str(uuid4()), expected_state=record['state'])


def test_admin_adjustment_notifies_real_owner_and_explicit_return_restores_booking(client, scheduling):
    base, route, operator, period, foreign = scheduling
    Work(client, base).advance().advance()
    Work(client, base, equipment_id='B').advance().advance()
    production = Work(client, base, 'planting', **period).advance().advance().advance()
    options = _ok(operator.get(route, params=dict(start=period['start_at'], end=period['end_at'])))
    spare, booked = options['choices']
    assert spare['equipment_id'] == 'B' and booked['conflicts'][0]['task_id']==production.row['id']
    command = _allocation(operator, route, period, 'BOOK-01', 'request')
    assert operator.post(route, json={**command, 'action':'reserve'}).status_code == 409
    assert operator.post(route, json=command, headers={'X-Workspace-ID':foreign}).status_code == 404
    assert _ok(operator.post(route, json=command))['saved']
    assert _ok(operator.post(route, json=command))['saved']
    engine().dispose()
    record, = _ok(client.get(route))['records']
    approve = _command(record, 'approve')
    assert operator.post(route, json=approve).status_code == 403
    assert _ok(client.post(route, json=approve))['saved']
    assert _ok(client.post(route, json=approve))['saved']
    inbox = base.removesuffix('/tasks')+'/dispatch-inbox'
    item, = _ok(client.get(inbox))
    assert item['task_id']==production.row['id'] and item['state']=='reserved'
    affected = production.url + '/dispatch'
    assigned = _ok(client.get(affected))['records'][0]
    assert assigned['can_ack']
    _ok(client.post(affected, json=_command(assigned,'ack')))
    assert not _ok(client.get(inbox))
    issue = Work(client, base, parent=production, **period).advance().advance()
    issue.rejection('应急核查')
    _ok(operator.post(route, json=_command(record, 'release')))
    engine().dispose()
    assert _ok(client.get(inbox))[0]['state']=='released'
    assert client.post(affected, json=_command(assigned,'ack')).status_code == 409
    issue.advance()
    assert _ok(client.get(affected))['records'][0]['state']=='released'
    with Session(engine()) as db:
        assert len(db.scalars(select(IndustryDispatch).filter_by(task_id=record['task_id'])).all()) == 1


def test_separate_emergency_orders_cannot_double_book_crew_or_unsafe_machine(client, scheduling):
    base, route, operator, period, _ = scheduling
    Work(client, base).advance().advance()
    Work(client, base, equipment_id='B').advance().advance()
    Work(client, base, equipment_id='C').advance().advance(availability='故障')
    bad = _allocation(operator, route, period, 'C', 'reserve')
    assert operator.post(route, json=bad).status_code == 409
    command = _allocation(operator, route, period, 'BOOK-01', 'reserve')
    with ThreadPoolExecutor(max_workers=2) as tasks:
        replies = list(tasks.map(lambda _:operator.post(route, json={**command, 'request_id':str(uuid4())}), range(2)))
    assert sorted(r.status_code for r in replies)==[200,409]
    double = _allocation(operator, route, period, 'B', 'reserve')
    assert operator.post(route, json=double).status_code==409
    production = Work(client, base, 'planting', operator_name='巡查二班', equipment_id='B', **period)
    production.advance().advance().rejection('人员或班组')


def test_inspection_change_after_request_blocks_approval(client, scheduling):
    base, route, operator, period, _ = scheduling
    Work(client, base).advance().advance()
    Work(client, base, 'planting', **period).advance().advance().advance()
    _ok(operator.post(route, json=_allocation(operator,route,period,'BOOK-01','request')))
    request, = _ok(client.get(route))['records']
    Work(client, base).advance().advance(availability='待保养')
    assert client.post(route, json=_command(request,'approve')).status_code==409
    _ok(client.post(route, json=_command(request,'decline')))
    assert _ok(operator.get(route))['records'][0]['state']=='declined'


def test_manual_crew_only_booking_and_two_orders_need_separate_acknowledgement(client, scheduling):
    base, route, operator, period, _ = scheduling
    Work(client, base).advance().advance()
    crew = Work(client, base, 'planting', equipment_id='', operator_name='二班', **period)
    crew.advance().advance().advance()
    command = _allocation(operator, route, period, 'BOOK-01', 'reserve', crew='二班')
    assert operator.post(route, json=command).status_code == 409
    machine = Work(client, base, 'harvest', operator_name='一班', **period)
    machine.advance().advance().advance()
    _ok(operator.post(route, json=_allocation(operator, route, period, 'BOOK-01', 'request', crew='二班')))
    request, = _ok(client.get(route))['records']
    assert len(request['affected']) == 2
    _ok(client.post(route, json=_command(request, 'approve')))
    inbox = base.removesuffix('/tasks') + '/dispatch-inbox'
    expected = {crew.row['id'], machine.row['id']}
    items = _ok(client.get(inbox))
    assert len(items) == 2 and {item['task_id'] for item in items} == expected
    link = crew.url+'/dispatch'
    item, = _ok(client.get(link))['records']
    assert item['can_ack']
    _ok(client.post(link, json=_command(item,'ack')))
    engine().dispose()
    assert _ok(client.get(link))['records'][0]['can_ack'] is False
    assert client.post(link, json=_command(item,'ack')).status_code == 409
    remaining, = _ok(client.get(inbox))
    assert remaining['task_id'] == machine.row['id']
    _ok(client.post(machine.url+'/dispatch', json=_command(item,'ack')))
    assert not _ok(client.get(inbox))
    _ok(operator.post(route, json=_command(item, 'release')))
    assert {entry['task_id'] for entry in _ok(client.get(inbox))} == expected


@pytest.mark.parametrize('change', ['handoff', 'revoked'])
def test_admin_must_decline_after_original_dispatch_authority_expires(client, scheduling, change):
    from generic_agents.models import User
    from tests.test_forest_response import VALID

    base, route, operator, period, _ = scheduling
    Work(client, base).advance().advance()
    Work(client, base, 'planting', **period).advance().advance().advance()
    _ok(operator.post(route, json=_allocation(operator,route,period,'BOOK-01','request')))
    request, = _ok(client.get(route))['records']
    if change == 'handoff':
        path = route.removesuffix('/dispatch')
        row = _ok(operator.get(path))
        fields = RESPONSE['response']['steps'][0]['fields']
        answers = {f['key']: VALID['response'][f['key']] for f in fields}
        row = _post(operator, path, row, 'advance', answers=answers, note='交接')
        _post(operator, path, row, 'accept')
    else:
        user = _ok(operator.get('/api/me'))['user_id']
        with Session(engine()) as db, db.begin():
            db.get(User, user).active = False
    assert client.post(route, json=_command(request,'approve')).status_code in (403, 409)
    assert _ok(client.get(route))['records'][0]['state']=='requested'
    _ok(client.post(route, json=_command(request,'decline')))
    assert _ok(client.get(route))['records'][0]['state']=='declined'


def test_admin_applicant_cannot_approve_own_request_even_after_role_change(client, scheduling, account):
    from generic_agents.models import Membership

    base, route, operator, period, _ = scheduling
    Work(client, base).advance().advance()
    Work(client, base, 'planting', **period).advance().advance().advance()
    requester = _ok(operator.get('/api/me'))['user_id']
    manager = _ok(client.get('/api/me'))['user_id']

    def set_role(user, role):
        with Session(engine()) as db, db.begin():
            db.scalar(select(Membership).filter_by(workspace_id=account[2], user_id=user)).role = role

    set_role(requester, 'admin')
    set_role(manager, 'operator')
    assert not _ok(operator.get(route))['has_approver']
    inbox = base.removesuffix('/tasks') + '/dispatch-inbox'
    _ok(operator.post(route, json=_allocation(operator, route, period, 'BOOK-01', 'request')))
    record, = _ok(operator.get(route))['records']
    assert not record['can_approve'] and record['can_withdraw']
    assert not _ok(operator.get(inbox))
    denied = operator.post(route, json=_command(record, 'approve'))
    assert denied.status_code == 403 and '本人' in denied.json()['detail']
    assert _ok(operator.get(route))['records'][0]['state'] == 'requested'
    _ok(operator.post(route, json=_command(record, 'withdraw')))
    _ok(operator.post(route, json=_allocation(operator, route, period, 'BOOK-01', 'request')))
    set_role(manager, 'admin')
    assert _ok(operator.get(route))['has_approver']
    assert not _ok(operator.get(inbox))
    pending, = _ok(client.get(inbox))
    current, = [r for r in _ok(client.get(route))['records'] if r['state'] == 'requested']
    assert pending['id'] == current['id'] and current['can_approve'] and current['can_decline']
    assert operator.post(route, json=_command(current, 'approve')).status_code == 403
    _ok(client.post(route, json=_command(current, 'approve')))
    assert any(r['state'] == 'reserved' for r in _ok(operator.get(route))['records'])

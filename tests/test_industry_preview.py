"""Generate real, isolated human previews without deriving operational authority."""
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from generic_agents.api import app
from generic_agents.db import engine
from generic_agents.industry_preview import _manual_steps, load_app
from generic_agents.models import (AuthSession, Capability, CloudCall, DomainInstance, InstanceRelease,
                                   Job, Membership, Memory, SetupMaterial, Task, User, Workspace)
from generic_agents.security import Principal, password_hash
from tests.test_setup_trial import _fixture, _ok

URL = '/api/industry-apps'


def _body(client, *, confirm=True, branch=False, changed=False):
    endpoint, revision = _fixture(client, confirm=confirm, branch=branch, changed=changed)
    owner = _ok(client.get('/api/instances/members'))[0]['id']
    return {'revision': revision, 'request_id': str(uuid4()), 'name': '  河道协作  ', 'domain': '水务',
            'keys': [endpoint.split('/')[-2]], 'confirm_manual': True,
            'bindings': {'业务负责人': owner, '现场核查人员': owner}}


def _operational_counts():
    with Session(engine()) as db:
        return [db.scalar(select(func.count()).select_from(m))
                for m in (Capability, Task, Job, CloudCall, Memory)]


def _requester(account):
    with Session(engine()) as db:
        user = db.scalar(select(User).where(User.username == account[0]))
        session = db.scalar(select(AuthSession).where(AuthSession.user_id == user.id))
        return Principal(user.id, account[2], 'admin', session.id)


def test_generate_frozen_preview_deduplicate_and_reload(client, account):
    body = _body(client, branch=True)
    before = _operational_counts()
    setup = _ok(client.get('/api/setup/draft'))
    first = _ok(client.post(URL, json=body))
    assert first['name'] == '河道协作' and first['domain'] == '水务'
    assert first['source']['status'] == 'needs_input'
    flow = first['businesses'][0]
    assert flow['name'] == '异常复核' and flow['key'] == body['keys'][0]
    assert flow['citations'] and flow['steps'][1]['citations']
    assert [step['role'] for step in flow['steps']] == ['业务负责人', '业务负责人', '现场核查人员']
    assert flow['steps'][0]['condition'] == '有现场资料' and flow['steps'][0]['elseId'] == 's2'
    assert all('execution' not in s and 'planning_tools' not in s for s in flow['steps'])
    assert first == _ok(client.post(URL, json=body))
    assert first == _ok(client.post(URL, json={**body, 'request_id': str(uuid4())}))
    assert client.post(URL, json={**body, 'name': '另一应用'}).status_code == 409
    engine().dispose()
    assert _ok(client.get(URL + '/' + first['id'])) == first
    assert _ok(client.get(URL)) == [{'id': first['id'], 'name': '河道协作', 'domain': '水务',
                                     'created_at': first['created_at'], 'business_count': 1}]
    actor = _requester(account)
    with Session(engine()) as db:
        assert load_app(db, actor, first['id'], for_write=True) == first
        instance = db.get(DomainInstance, first['id'])
        assert instance.status == 'trial' and instance.active_release_id is None
        assert instance.namespace.startswith('trial_')
        release = db.get(InstanceRelease, first['release_id'])
        assert release.status == 'trial' and release.id == first['release_id']
        assert release.package_id is None and release.data['available_business_ids'] == []
    assert _ok(client.get('/api/setup/draft')) == setup
    assert _operational_counts() == before


def test_formal_endpoints_cannot_convert_or_expose_trial(client):
    body = _body(client)
    frozen = _ok(client.post(URL, json=body))
    base = '/api/instances'
    detail = base + '/' + frozen['id']
    assert _ok(client.get(base)) == []
    assert client.get(detail + '/releases').status_code == 404
    assert client.get(detail + '/objects').status_code == 404
    check = {'revision': body['revision'], 'instance_id': frozen['id'], 'objects': []}
    assert client.post(base + '/check', json=check).status_code == 404
    assert client.post(base, json={**check, 'confirm_configuration': True,
                                  'confirmed_configuration_hash': '0'*64}).status_code == 404
    assert client.post(detail + '/pause', json={'version': 1}).status_code == 404
    assert client.post(detail + '/activate', json={
        'version': 1, 'release_id': frozen['release_id'], 'business_ids': body['keys'],
        'confirm_human_workflow_scope': True}).status_code == 404
    assert _ok(client.get(URL + '/' + frozen['id'])) == frozen


def test_invalid_requests_never_create_records(client):
    body = _body(client)
    for edit in [{'confirm_manual': False}, {'confirm_manual': 1}, {'bindings': {}},
                 {'bindings': {**body['bindings'], '尝试扩权': 'unknown'}},
                 {'keys': []}, {'keys': body['keys'] * 2}, {'domain': ' '}, {'name': '字' * 81},
                 {'keys': ['unreviewed']}, {'confirm_automation': True},
                 {'bindings': {**body['bindings'], '业务负责人': str(uuid4())}}]:
        assert client.post(URL, json={**body, **edit}).status_code in [409, 422]
    assert _ok(client.get(URL)) == []


@pytest.mark.parametrize('kwargs', [{'confirm': False}, {'changed': True}])
def test_refuse_missing_confirmation_or_revision_disagreement(client, kwargs):
    assert client.post(URL, json=_body(client, **kwargs)).status_code == 409
    assert _ok(client.get(URL)) == []


def test_source_change_blocks_writes_not_history_and_digest_mismatch_blocks_read(client, account):
    frozen = _ok(client.post(URL, json=_body(client)))
    actor = _requester(account)
    with Session(engine()) as db:
        material = db.get(SetupMaterial, frozen['source']['id'])
        material.archived = True
        db.commit()
    assert _ok(client.get(URL + '/' + frozen['id'])) == frozen
    with Session(engine()) as db, pytest.raises(HTTPException) as exc:
        load_app(db, actor, frozen['id'], for_write=True)
    assert exc.value.status_code == 409
    with Session(engine()) as db:
        release = db.get(InstanceRelease, frozen['release_id'])
        release.data = {**release.data, 'snapshot': {**release.data['snapshot'], 'name': '被更改的名称'}}
        db.commit()
    assert client.get(URL + '/' + frozen['id']).status_code == 409


def test_real_actor_scope_and_revoked_binding(client, account):
    body = _body(client)
    password = uuid4().hex
    with Session(engine()) as db:
        user = User(username='operator-' + uuid4().hex, password_hash=password_hash(password))
        another = Workspace(name='不同工作区')
        db.add_all([user, another]); db.flush()
        first = Membership(workspace_id=account[2], user_id=user.id, role='operator')
        db.add_all([first, Membership(workspace_id=another.id, user_id=user.id, role='admin')])
        db.flush()
        user_id, username, other_ws, membership = user.id, user.username, another.id, first.id
        db.commit()
    private = _ok(client.post(URL, json=body))
    assigned = {**body, 'request_id': str(uuid4()),
                'bindings': {**body['bindings'], '现场核查人员': user_id}}
    shared = _ok(client.post(URL, json=assigned))
    assert shared['id'] != private['id']
    with TestClient(app) as other:
        login = _ok(other.post('/api/login', json={'username': username, 'password': password}))
        other.headers.update({'X-CSRF-Token': login['csrf_token'], 'X-Workspace-ID': account[2]})
        assert [r['id'] for r in _ok(other.get(URL))] == [shared['id']]
        assert _ok(other.get(URL + '/' + shared['id'])) == shared
        assert other.get(URL + '/' + private['id']).status_code == 404
        assert other.post(URL, json=assigned).status_code == 403
        other.headers['X-Workspace-ID'] = other_ws
        assert _ok(other.get(URL)) == []
        assert other.get(URL + '/' + shared['id']).status_code == 404
        assert other.post(URL, json=assigned).status_code == 409
        other.headers['X-Workspace-ID'] = account[2]
        with Session(engine()) as db:
            db.get(Membership, membership).role = 'viewer'
            db.commit()
        assert other.get(URL).status_code == 403
    assert _ok(client.get(URL + '/' + shared['id'])) == shared
    with Session(engine()) as db, pytest.raises(HTTPException) as exc:
        load_app(db, _requester(account), shared['id'], for_write=True)
    assert exc.value.status_code == 409


def test_concurrent_requests_for_same_assignment_are_one_version(client):
    body = _body(client)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(client.post, URL, json={**body, 'request_id': str(uuid4())}) for _ in range(2)]
    assert _ok(results[0].result()) == _ok(results[1].result())
    assert len(_ok(client.get(URL))) == 1


@pytest.mark.parametrize('edit', [
    {'condition': []}, {'id': {}}, {'nextId': 'unknown'}, {'nextId': 'end'},
    {'condition': '需要复核', 'elseId': 'unknown'}])
def test_invalid_branch_rejected_before_trial(edit):
    steps = [{'id': key, 'name': '核对', 'output': '结果', 'agent': '业务智能体'} for key in ('a', 'b')]
    steps[0].update(edit)
    with pytest.raises(HTTPException) as caught:
        _manual_steps(steps)
    assert caught.value.status_code in (409, 422)


def test_cyclic_branch_rejected_and_manual_roles_resolved():
    steps = [{'id': key, 'name': '核对', 'output': '结果', 'agent': agent}
             for key, agent in [('a', '多模感知智能体'), ('b', '数据管理智能体')]]
    assert [step['role'] for step in _manual_steps(steps)] == ['观测核对人员', '资料核对人员']
    steps[1].update(condition='仍需核对', nextId='a', elseId='end')
    with pytest.raises(HTTPException) as caught:
        _manual_steps(steps)
    assert caught.value.status_code == 422

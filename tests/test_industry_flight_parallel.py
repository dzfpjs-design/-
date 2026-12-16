"""A missing aircraft response must not block field verification or pretend to be success."""
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from generic_agents.api import app
from generic_agents.db import engine
from generic_agents.industry_worker import process_app
from generic_agents.models import Audit, Membership
from tests.test_industry_flight import _requests_for
from tests.test_industry_supplement import _dispatch
from tests.test_industry_task_versions import _update
from tests.test_industry_tasks import _command, _operator, _post
from tests.test_setup_trial import _ok


def test_unconfirmed_aircraft_does_not_block_field_work_and_only_matched_receipt_settles(
        client, account, monkeypatch):
    provider, _, _, path = _dispatch(client, account, monkeypatch)
    endpoint = path + '/aircraft'
    reconcile = endpoint + '/reconcile'
    application = _ok(client.get(path.split('/tasks/')[0]))
    row = _ok(client.get(path))
    assert client.post(reconcile, json={}).status_code == 409
    row['version'] = _post(client, endpoint, row, 'plan')['version']
    start = _command(row, 'start')
    row['version'] = _ok(client.post(endpoint, json=start))['version']
    assert _ok(client.get(endpoint))['can_continue_field']
    # A mistaken provider echo and new client nonce cannot dispatch twice.
    read = provider.read

    def echo(db, scope):
        return {**read(db, scope), 'actions': ['plan', 'start']}

    monkeypatch.setattr(provider, 'read', echo)
    assert _ok(client.get(endpoint))['actions'] == []
    for action in ('plan', 'start'):
        assert client.post(endpoint, json=_command(row, action)).status_code == 409
    monkeypatch.setattr(provider, 'read', read)
    provider.offline = True
    state = _ok(client.get(endpoint))
    assert not state['available'] and state['can_continue_field'] and state['version'] == row['version']
    assert client.post(path, json=_command(row, 'advance', note='等待回执')).status_code == 409
    assert client.post(path, json=_command(row, 'save', continue_field=True)).status_code == 422
    handoff = _command(row, 'advance', continue_field=True, note='先安排现场核查')
    row = _ok(client.post(path, json=handoff))
    assert row['history'][-1]['aircraft_pending'] and row['history'][-1]['continue_field']
    assert row['aircraft_review']['pending'] and row['aircraft_review']['can_reconcile']
    assert _ok(client.post(path, json=handoff))['version'] == row['version']
    assert client.post(endpoint, json=start).status_code == 409
    assert client.post(reconcile, json={'status':'ended'}).status_code == 422
    assert client.post(reconcile, json={}).status_code == 503
    assert _update(client, application).status_code == 409

    def tick():
        assert process_app(account[2], application['id'])

    engine().dispose()
    tick()
    row = _ok(client.get(path))
    assert row['coordination']['stage'] == 'field' and row['aircraft_review']['pending']
    row = _post(client, path, row, 'accept')
    _post(client, path, row, 'advance', findings={'field':'alarm'}, note='现场已核对')
    tick()
    tick()
    row = _ok(client.get(path))
    assert row['coordination']['stage'] == 'decide' and row['aircraft_review']['pending']
    row = _post(client, path, row, 'accept')
    row = _post(client, path, row, 'save', note='保留核实意见')
    assert client.post(path, json=_command(row, 'advance')).status_code == 409
    assert _update(client, application).status_code == 409
    provider.offline = False
    assert client.post(reconcile, json={}).status_code == 409
    signatory = _ok(client.get('/api/me'))['user_id']
    projected = {}

    def terminal(db, scope):
        assert scope.user_id == signatory and scope.step_id == start['step_id']
        return {**read(db, scope), 'status':'ended', 'actions':[], **projected}

    monkeypatch.setattr(provider, 'read', terminal)
    for change in ({'source':'simulated'}, {'last_request_id':str(uuid4())},
                   {'device_id':'other'}, {'actions':['start']}):
        projected = change
        assert client.post(reconcile, json={}).status_code == 503
        assert _ok(client.get(path))['aircraft_review']['pending']
    projected = {}
    with TestClient(app) as manager:
        actor, _, foreign = _operator(manager, account[2])
        assert manager.post(reconcile, json={}).status_code == 403
        assert manager.post(reconcile, json={}, headers={'X-Workspace-ID':foreign}).status_code == 404
        with Session(engine()) as db, db.begin():
            db.scalar(select(Membership).filter_by(workspace_id=account[2], user_id=actor)).role = 'admin'
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: _ok(manager.post(reconcile, json={})), range(2)))
        assert results[0] == results[1] and not results[0]['pending']
    engine().dispose()
    verified = _ok(client.get(path))
    assert verified['version'] == row['version'] and verified['note'] == row['note']
    assert verified['aircraft_review'] == results[0]
    with Session(engine()) as db:
        assert db.scalar(select(func.count()).select_from(Audit).where(
            Audit.object_id == row['id'], Audit.actor_id == actor,
            Audit.action == 'industry.aircraft.reconciled')) == 1
    assert _requests_for(row['id']) == 2
    assert _ok(_update(client, application))['release_number'] == 2
    assert _post(client, path, verified, 'advance')['status'] == 'completed'
    assert _ok(client.get(path))['aircraft_review'] == results[0]


def test_no_device_does_not_create_a_fictitious_pending_receipt(client, account, monkeypatch):
    provider, _, _, path = _dispatch(client, account, monkeypatch)
    provider.offline = True
    row = _ok(client.get(path))
    handoff = _post(client, path, row, 'advance', note='安排现场核查', continue_field=True)
    assert handoff['history'][-1]['continue_field']
    assert 'aircraft_review' not in handoff and 'aircraft_pending' not in handoff['history'][-1]
    assert not _requests_for(row['id'])


def test_missing_device_audit_keeps_inbox_readable_without_settling(client, account, monkeypatch):
    provider, _, _, path = _dispatch(client, account, monkeypatch)
    row = _ok(client.get(path))
    row['version'] = _post(client, path + '/aircraft', row, 'plan')['version']
    provider.offline = True
    row = _post(client, path, row, 'advance', note='继续现场核查', continue_field=True)
    with Session(engine()) as db, db.begin():
        event = db.scalar(select(Audit).where(
            Audit.object_id == row['id'], Audit.action == 'industry.aircraft.plan'))
        event.data = {**event.data, 'binding': None}
    inbox, = _ok(client.get(path.rsplit('/',1)[0]))['items']
    assert inbox['aircraft_review']['pending']
    assert not inbox['aircraft_review']['can_reconcile']
    assert _ok(client.get(path))['aircraft_review'] == inbox['aircraft_review']
    assert client.post(path+'/aircraft/reconcile', json={}).status_code == 409
    application = _ok(client.get(path.split('/tasks/')[0]))
    assert _update(client, application).status_code == 409
    assert _requests_for(row['id']) == 1


def test_check_request_resolves_lost_reply_without_replay_or_late_dispatch(client, account, monkeypatch):
    provider, _, _, path = _dispatch(client, account, monkeypatch)
    endpoint = path + '/aircraft'
    check = endpoint + '/check-request'
    row = _ok(client.get(path))
    missing = _command(row, 'plan')
    provider.fail_after_insert = True
    assert client.post(endpoint, json=missing).status_code == 503
    provider.fail_after_insert = False
    for _ in range(2):
        assert _ok(client.post(check, json=missing)) == dict(recorded=False, version=row['version'])
    assert client.post(endpoint, json=missing).status_code == 409
    assert not _requests_for(row['id'])
    valid = _command(row, 'plan')
    applied = _ok(client.post(endpoint, json=valid))
    provider.offline = True
    engine().dispose()
    assert _ok(client.post(check, json=valid)) == dict(recorded=True, version=applied['version'])
    assert client.post(check, json={**valid, 'action': 'start'}).status_code == 409
    assert _requests_for(row['id']) == 1
    with TestClient(app) as other:
        actor, _, foreign = _operator(other, account[2])
        assert other.post(check, json=valid, headers={'X-Workspace-ID': foreign}).status_code == 404
        assert other.post(check, json=_command(row, 'plan')).status_code == 404
        with Session(engine()) as db, db.begin():
            db.scalar(select(Membership).filter_by(workspace_id=account[2], user_id=actor)).role = 'admin'
        assert other.post(check, json=_command(row, 'plan')).status_code == 403
    row['version'] = applied['version']
    dispatch = _post(client, path, row, 'advance', continue_field=True, note='安排人员核查')
    assert dispatch['history'][-1]['aircraft_pending']
    assert _ok(client.post(check, json=valid))['recorded']
    assert _requests_for(row['id']) == 1


def test_race_between_request_and_its_check_has_one_durable_outcome(client, account, monkeypatch):
    _, _, _, path = _dispatch(client, account, monkeypatch)
    endpoint = path + '/aircraft'
    check = endpoint + '/check-request'
    row = _ok(client.get(path))
    cmd = _command(row, 'plan')
    with ThreadPoolExecutor(max_workers=2) as pool:
        posting = pool.submit(client.post, endpoint, json=cmd)
        verifying = pool.submit(client.post, check, json=cmd)
        result = _ok(verifying.result())
        assert posting.result().status_code == (200 if result['recorded'] else 409)
    engine().dispose()
    assert _ok(client.post(check, json=cmd)) == result
    assert _requests_for(row['id']) == int(result['recorded'])

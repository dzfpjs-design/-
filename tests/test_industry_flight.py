"""Trial-only simulation, including replay, failure paths and human handoff."""
from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from generic_agents import industry_coordination
from generic_agents.api import app
from generic_agents.db import engine
from generic_agents.industry_flight import IndustryFlight
from tests.test_industry_preview import URL, _body, _operational_counts
from tests.test_industry_tasks import _command, _create, _operator, _post
from tests.test_setup_trial import _ok


def _workflow(client, monkeypatch, field_user=None):
    # Only shorten stage recognition for this three-step test document. Keep
    # opt-in, approvers, original-material checks and dispatch guards intact.
    monkeypatch.setattr(industry_coordination, 'profile', lambda steps: dict(zip(
        [step['id'] for step in steps], ['dispatch', 'field', 'decide'])))
    body = _body(client)
    if field_user:
        members = _ok(client.get('/api/instances/members'))
        body['bindings']['业务负责人'] = next(m['id'] for m in members if m['role'] == 'admin')
        body['bindings']['现场核查人员'] = field_user
    instance = _ok(client.post(URL, json=body))
    return URL + '/' + instance['id'] + '/tasks', body['keys'][0]


def _new(client, base, key, coordinated=True):
    row = _ok(client.post(base, json=_create(key, coordinated=coordinated)))
    return base + '/' + row['id'], row


def _apply(client, url, row, action, **options):
    result = _post(client, url + '/flight', row, action, **options)
    assert result['version'] == row['version'] + 1
    return {**row, **result}


def test_exercise_approval_and_safe_end_do_not_verify_or_advance(client, monkeypatch):
    base, key = _workflow(client, monkeypatch)
    before = _operational_counts()
    for scenario in ['normal', 'grounded', 'lost_link', 'low_battery']:
        url, row = _new(client, base, key)
        assert _ok(client.get(url))['coordination']['flight'] is None
        row = _post(client, url, row, 'accept')
        row = _apply(client, url, row, 'plan', scenario=scenario)
        assert row['flight']['status'] == 'planned'
        plan = row['flight']['plan']
        assert plan['duration_seconds'] == 2 * plan['distance_m'] / plan['speed_m_s'] + plan['observation_seconds']
        row = _apply(client, url, row, 'start')
        initial = 'flying' if scenario == 'normal' else scenario
        assert row['flight']['status'] == initial
        assert client.post(url, json=_command(row, 'advance', note='绕过处置')).status_code == 409
        expected = ['planned', initial]
        if initial != 'grounded':
            assert client.post(url + '/flight', json=_command(row, 'finish')).status_code == 409
            row = _apply(client, url, row, 'return')
            expected.append('returning')
        row = _apply(client, url, row, 'finish')
        engine().dispose()
        read = _ok(client.get(url))
        flight = read['coordination']['flight']
        assert flight == row['flight'] and flight['simulated'] and not flight['field_verified']
        assert [entry['status'] for entry in flight['history']] == [*expected, 'ended']
        assert all(entry['username'] and entry['at'] and entry['message'] for entry in flight['history'])
        assert bool(flight['observation']) == (scenario == 'normal')
        assert read['current_step_id'] == row['current_step_id'] and read['status'] == 'in_progress'
        assert not read['history'] and not read['attachment_ids'] and not read['findings'] and not read['note']
        assert client.post(url, json=_command(row, 'advance')).status_code == 422
        moved = _post(client, url, row, 'advance', note='请现场核查')
        assert moved['status'] == 'pending'
        assert _ok(client.get(url))['coordination']['flight'] == flight
        if scenario == 'normal':
            field = _post(client, url, moved, 'accept')
            assert client.post(url, json=_command(field, 'advance', note='仅有模拟结果')).status_code == 422
            review = _post(client, url, field, 'advance', note='人工未能核实', findings={'field': 'unknown'})
            final = _post(client, url, review, 'accept')
            _post(client, url, final, 'advance', note='保留待核记录')
            archived = _ok(client.get(url))
            assert archived['status'] == 'completed' and archived['coordination']['flight'] == flight
            assert client.post(url + '/flight', json=_command(final, 'start')).status_code == 409
    assert _operational_counts() == before


def test_exercise_role_scope_stale_clients_and_lost_replies(client, account, monkeypatch):
    with TestClient(app) as other:
        operator, _, foreign = _operator(other, account[2])
        base, key = _workflow(client, monkeypatch, operator)
        ordinary, first = _new(client, base, key, coordinated=False)
        first = _post(client, ordinary, first, 'accept')
        assert client.post(ordinary + '/flight', json=_command(first, 'plan', scenario='normal')).status_code == 409
        url, row = _new(client, base, key)
        endpoint = url + '/flight'
        assert client.post(endpoint, json=_command(row, 'plan', scenario='normal')).status_code == 409
        row = _post(client, url, row, 'accept')
        plan = _command(row, 'plan', scenario='normal')
        assert other.post(endpoint, json=plan).status_code == 403
        assert other.post(endpoint, json=plan, headers={'X-Workspace-ID': foreign}).status_code == 404
    assert client.post(endpoint, json={**plan, 'device_id': 'external'}).status_code == 422
    assert client.post(endpoint, json={**plan, 'step_id': 'elsewhere'}).status_code == 409
    assert client.post(endpoint, json=_command(row, 'plan')).status_code == 422
    assert client.post(endpoint, json=_command(row, 'start')).status_code == 409
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = [pool.submit(client.post, endpoint, json=plan) for _ in range(2)]
    result = _ok(replies[0].result())
    assert result == _ok(replies[1].result())
    assert client.post(endpoint, json={**plan, 'scenario': 'grounded'}).status_code == 409
    assert client.post(endpoint, json=_command(row, 'start')).status_code == 409
    row = {**row, **result}
    assert client.post(endpoint, json=_command(row, 'start', scenario='lost_link')).status_code == 422
    cancelled = _apply(client, url, row, 'finish')
    assert cancelled['flight']['status'] == 'ended'
    assert _ok(client.post(endpoint, json=plan))['flight'] == cancelled['flight']
    assert client.post(endpoint, json=_command(cancelled, 'plan', scenario='normal')).status_code == 409
    assert client.post(endpoint, json=_command(cancelled, 'start')).status_code == 409
    other_url, other_task = _new(client, base, key)
    other_task = _post(client, other_url, other_task, 'accept')
    assert client.post(other_url + '/flight', json=plan).status_code == 409
    assert not _ok(client.get(other_url))['coordination']['flight']
    with Session(engine()) as db:
        assert db.scalar(select(func.count()).select_from(IndustryFlight).where(
            IndustryFlight.workspace_id == account[2])) == 1

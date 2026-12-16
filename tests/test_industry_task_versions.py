"""Existing work keeps its version while authorization and dispatch remain live."""
from uuid import uuid4

from generic_agents.db import engine
from generic_agents.industry_worker import process_app
from tests.test_forest_workflows import DRAFT
from tests.test_industry_automation import smoke_app
from tests.test_industry_flight import _install
from tests.test_industry_observation import _ingest, _sources
from tests.test_industry_preview import URL
from tests.test_industry_tasks import _create, _inbox, _photo, _post
from tests.test_setup_trial import _ok


def _update(client, old):
    return client.post(URL, json=dict(
        revision=_ok(client.get(DRAFT))['revision'], request_id=str(uuid4()),
        target_id=old['id'], base_release_id=old['release_id'], execution='agents',
        name='林区联防', domain=old['domain'], confirm_manual=True,
        bindings={k: v['user_id'] for k, v in old['roles'].items()},
        keys=[b['key'] for b in old['businesses']]))


def test_historical_task_pin_receipt_photo_and_queue(client, account):
    first = smoke_app(client)
    base = URL + '/' + first['id'] + '/tasks'
    key = first['businesses'][0]['key']
    command = _create(key, title='北区核查')
    row = _ok(client.post(base, json=command))
    path = base + '/' + row['id']
    accepted = _post(client, path, row, 'accept')
    original = _ok(_photo(client, path, accepted))['id']
    _post(client, path, accepted, 'save', attachment_ids=[original], note='需核查')
    second = _ok(_update(client, first))
    engine().dispose()
    # Same request, including a legacy request with no explicit version.
    replay = _ok(client.post(base, json=command))
    assert replay['id'] == row['id'] and replay['release_number'] == 1
    assert replay['attachment_ids'] == [original] and replay['note'] == '需核查'
    assert client.get(path + '/photos/' + original).status_code == 200
    assert _ok(_photo(client, path, replay))['id'] == original
    assert _ok(client.get(path))['task_app']['name'] == first['name']
    assert client.post(base, json=_create(key)).status_code == 409
    assert client.post(base, json=_create(key, release_id=first['release_id'])).status_code == 409
    new = _ok(client.post(base, json=_create(key, urgent=True, release_id=second['release_id'])))
    assert new['release_number'] == 2
    assert new['business_name'] and new['current_step_name'] and new['owner_name']
    assert _inbox(client, base, 'mine', limit=1)['items'] == [new]
    assert _inbox(client, base, 'mine', limit=1, offset=1)['items'] == [replay]
    row = _post(client, path, replay, 'advance')
    row = _post(client, path, row, 'accept')
    row = _post(client, path, row, 'advance', note='安排核查')
    assert row['automation']['state'] == 'queued'
    assert process_app(account[2], first['id'])
    assert _ok(client.get(path))['automation']['state'] == 'needs_input'
    assert len(_inbox(client, base)['items']) == 2


def test_automatic_alert_not_redispatched_and_current_authorization_applies(client):
    first = smoke_app(client)
    p, grants, binding, _ = _sources(client, first)
    _ok(client.put(grants, json=binding))
    _ingest(client, binding, {'smoke_concentration': 95})
    base = URL + '/' + first['id'] + '/tasks'
    assert process_app(p.workspace_id, first['id'])
    row, = _inbox(client, base)['items']
    path = base + '/' + row['id']
    _ok(_update(client, first))
    engine().dispose()
    assert not process_app(p.workspace_id, first['id'])
    assert len(_inbox(client, base)['items']) == 1
    for _ in range(2):
        row = _post(client, path, row, 'accept')
        row = _post(client, path, row, 'advance', note='核对完成')
    # Revocation after publication applies even to an already queued old task.
    latest, = _ok(client.get(grants))['grants']
    _ok(client.put(grants, json={**binding, 'version': latest['version'], 'bound': False}))
    assert process_app(p.workspace_id, first['id'])
    assert _ok(client.get(path))['automation']['state'] == 'needs_input'
    latest, = _ok(client.get(grants))['grants']
    _ok(client.put(grants, json={**binding, 'version': latest['version']}))
    assert process_app(p.workspace_id, first['id'])
    resumed = _ok(client.get(path))
    assert resumed['release_id'] == first['release_id']
    assert resumed['coordination']['stage'] == 'field'
    assert resumed['history'][-1]['findings'] == {'sensor': 'alarm'}
    assert len(_inbox(client, base)['items']) == 1


def test_republishing_requires_signed_aircraft_dispatch(client, account, monkeypatch):
    first = smoke_app(client)
    base = URL + '/' + first['id'] + '/tasks'
    _install(client, account, base, monkeypatch)
    row = _ok(client.post(base, json=_create(first['businesses'][0]['key'])))
    path = base + '/' + row['id']
    row = _post(client, path, row, 'accept')
    row = _post(client, path, row, 'advance', note='值班已接报')
    row = _post(client, path, row, 'accept')
    row['version'] = _post(client, path + '/aircraft', row, 'plan')['version']
    assert _update(client, first).status_code == 409
    row['version'] = _post(client, path + '/aircraft', row, 'finish')['version']
    assert _update(client, first).status_code == 409
    _post(client, path, row, 'advance', note='调度已结束')
    assert _ok(_update(client, first))['release_number'] == 2


def test_signed_reservations_and_referred_tasks_survive_versions(client, monkeypatch):
    from generic_agents import industry_preview
    from generic_agents.forest_catalog import form_binding
    from tests import test_industry_booking as bookings

    # Isolate equipment scheduling from document classification. Use the
    # existing booking workflow and the normal publication/command handlers.
    body = bookings._body(client)
    steps = next(iter(_ok(client.get(DRAFT))['configuration']['flows'].values()))['steps']
    owner = next(iter(body['bindings'].values()))
    body.update(execution='agents', bindings={s['role']: owner for s in steps if s['agent'] == '人工确认'})
    original = industry_preview._snapshot

    def operational(db, user, request):
        frozen = original(db, user, request)
        frozen['roles'] = {'调度岗': next(iter(frozen['roles'].values()))}
        frozen['businesses'] = []
        for code, spec in bookings.PACK.items():
            manual = [dict(s, id=f's{idx}', candidateKey=f'forest_{code}_{idx}', agent='人工确认', role='调度岗')
                      for idx, s in enumerate(spec['steps'])]
            frozen['businesses'].append(dict(spec, key=code, steps=industry_preview._manual_steps(manual),
                                              **form_binding({'steps': manual})))
        return frozen

    monkeypatch.setattr(industry_preview, '_snapshot', operational)
    first = _ok(client.post(URL, json=body))
    base = URL + '/' + first['id'] + '/tasks'
    parent = bookings.Work(client, base, 'planting').advance().advance().advance()
    second = _ok(client.post(URL, json={**body, 'target_id': first['id'], 'base_release_id': first['release_id'],
                                       'name': '作业安排', 'request_id': str(uuid4())}))
    monkeypatch.setattr(bookings, '_create',
                        lambda *a, **kw: _create(*a, **kw, release_id=second['release_id']))
    unrelated = bookings.Work(client, base, 'harvest').advance().advance()
    unrelated.rejection('已安排')
    issue = bookings.Work(client, base, parent=parent).advance().advance().advance()
    assert _ok(client.get(issue.url))['parent']['id'] == parent.row['id']
    assert _ok(client.get(parent.url))['children'][0]['id'] == issue.row['id']
    sibling = bookings.Work(client, base, parent=parent).advance().advance()
    sibling.rejection('重复领用')

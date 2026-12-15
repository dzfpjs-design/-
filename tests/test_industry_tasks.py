"""Trial tasks use real memberships, immutable test releases and an isolated database."""
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from generic_agents.api import app
from generic_agents.db import engine
from generic_agents.industry_task_models import IndustryTask, IndustryTaskRequest
from generic_agents.models import Membership, SetupMaterial, User, Workspace
from generic_agents.security import password_hash
from tests.test_file_perception import png
from tests.test_industry_preview import _body, _operational_counts, URL
from tests.test_setup_trial import _ok


def _create(key, **changes):
    return {'business_key': key, 'title': '核对水位', 'subject': '二号站点', 'description': '水位突变',
            'urgent': False, 'request_id': str(uuid4()), **changes}


def _command(row, action, **changes):
    return {'action': action, 'version': row['version'], 'step_id': row['current_step_id'],
            'request_id': str(uuid4()), **changes}


def _post(client, url, row, action, **changes):
    return _ok(client.post(url, json=_command(row, action, **changes)))


def _operator(client, workspace_id):
    password = str(uuid4())
    with Session(engine()) as db:
        operator = User(username='operator-' + uuid4().hex, password_hash=password_hash(password))
        other = Workspace(name='第二工作区')
        db.add_all([operator, other])
        db.flush()
        identity, username, foreign = operator.id, operator.username, other.id
        db.add_all([Membership(workspace_id=workspace_id, user_id=identity, role='operator'),
                    Membership(workspace_id=foreign, user_id=identity, role='admin')])
        db.commit()
    login = _ok(client.post('/api/login', json={'username': username, 'password': password}))
    client.headers.update({'X-CSRF-Token': login['csrf_token'], 'X-Workspace-ID': workspace_id})
    return identity, username, foreign


def _photo(client, url, row):
    return client.post(url + '/photos', params={'step_id': row['current_step_id'], 'version': row['version']},
                       files={'file': ('test.png', png(), 'image/png')})


def _inbox(client, base, bucket='all', **filters):
    response = client.get(base, params={'bucket': bucket, **filters})
    assert 'no-store' in response.headers['Cache-Control'].split(', ')
    return _ok(response)


def test_handoff_draft_photo_visibility_and_archive(client, account):
    body = _body(client, branch=True)
    key = body['keys'][0]
    with TestClient(app) as field:
        operator, username, foreign = _operator(field, account[2])
        body['bindings']['现场核查人员'] = operator
        base = URL + '/' + _ok(client.post(URL, json=body))['id'] + '/tasks'
        before = _operational_counts()
        first = _ok(client.post(base, json=_create(key, urgent=True)))
        url = base + '/' + first['id']
        assert first['status'] == 'pending' and first['can_handle']
        assert _inbox(field, base, 'mine')['items'] == []
        assert _inbox(client, base, 'mine')['items'] == [first]
        assert field.post(url, json=_command(first, 'accept')).status_code == 403
        assert client.post(url, json=_command(first, 'save', note='未签收')).status_code == 409
        assert _photo(client, url, first).status_code == 409
        accepted = _post(client, url, first, 'accept')
        assert accepted['accepted_at'] and accepted['status'] == 'in_progress'
        assert client.post(url, json=_command(accepted, 'advance', note='未选分支')).status_code == 422
        assert _photo(field, url, accepted).status_code == 409
        photo = _ok(_photo(client, url, accepted))['id']
        link = url + '/photos/' + photo
        assert photo == _ok(_photo(client, url, accepted))['id']
        assert client.get(link).content == png()
        assert field.get(link).status_code == 404
        assert client.post(url, json=_command(accepted, 'save', attachment_ids=[photo, photo])).status_code == 422
        assert client.post(url, json=_command(accepted, 'save', attachment_ids=[str(uuid4())])).status_code == 422
        private = _command(accepted, 'save', note='待核对', condition_met=False, attachment_ids=[photo])
        draft = _ok(client.post(url, json=private))
        engine().dispose()
        assert _ok(client.get(url)) == draft == _ok(client.post(url, json=private))
        masked = _ok(field.get(url))
        assert masked == _inbox(field, base)['items'][0]
        assert not masked['can_handle'] and masked['note'] == '' and masked['attachment_ids'] == []
        assert masked['condition_met'] is None and masked['history'] == []
        assert field.post(url, json=private).status_code == 409
        submit = _command(draft, 'advance', note='材料不足，移交现场')
        moved = _ok(client.post(url, json=submit))
        assert moved == _ok(client.post(url, json=submit)) == _ok(client.post(url, json=private))
        assert moved['status'] == 'pending' and moved['current_step_id'] == 's2'
        assert moved['accepted_at'] is None and not moved['can_handle']
        assert moved['note'] == '' and moved['attachment_ids'] == [] and moved['condition_met'] is None
        stage, = moved['history']
        assert stage['attachment_ids'] == [photo] and stage['condition_met'] is False
        assert stage['accepted_at'] == accepted['accepted_at'] and stage['completed_at']
        assert stage['username'] == account[0] and stage['note'] == '材料不足，移交现场'
        assert field.get(link).content == png()
        assert client.post(url, json=_command(moved, 'accept')).status_code == 403  # no admin bypass
        assert _inbox(client, base, 'mine')['items'] == []
        mine = _inbox(field, base, 'mine')['items'][0]
        assert mine['id'] == moved['id'] and mine['can_handle']
        active = _post(field, url, mine, 'accept')
        assert field.post(url, json=_command(active, 'save', attachment_ids=[photo])).status_code == 422
        assert field.post(url, json=_command(active, 'save', condition_met=True)).status_code == 422
        assert field.post(url, json=_command(active, 'advance', note='   ')).status_code == 422
        own_photo = _ok(_photo(field, url, active))['id']
        own_link = url + '/photos/' + own_photo
        assert client.get(own_link).status_code == 404
        saved = _post(field, url, active, 'save', note='现场原稿', attachment_ids=[own_photo])
        assert _ok(client.get(url))['note'] == ''
        assert _ok(client.get(url))['attachment_ids'] == []
        assert _inbox(field, base, 'mine')['items'] == [saved]
        done = _post(field, url, saved, 'advance', note='现场已核对')
        assert done['status'] == 'completed' and not done['can_handle'] and done['current_step_id'] is None
        assert [s['step_id'] for s in done['history']] == ['s0', 's2']
        final = done['history'][-1]
        assert final['role'] == '现场核查人员' and final['username'] == username
        assert final['accepted_at'] == active['accepted_at'] and final['attachment_ids'] == [own_photo]
        assert client.get(own_link).content == png()
        assert _photo(field, url, active).status_code == 409
        assert field.post(url, json=_command(active, 'advance', note='改写归档')).status_code == 409
        assert _inbox(field, base, 'open')['items'] == _inbox(client, base, 'mine')['items'] == []
        engine().dispose()
        assert _ok(client.get(url)) == done == _inbox(client, base, 'completed')['items'][0]
        field.headers['X-Workspace-ID'] = foreign
        assert field.get(url).status_code == field.get(link).status_code == field.get(base).status_code == 404
        assert field.post(base, json=_create(key)).status_code == 404
        assert _operational_counts() == before
        with Session(engine()) as db:
            row = db.get(IndustryTask, done['id'])
            assert row.completed_at and row.history[-1]['user_id'] == operator


def test_duplicate_commands_races_and_revalidation(client):
    body = _body(client)
    key = body['keys'][0]
    base = URL + '/' + _ok(client.post(URL, json=body))['id'] + '/tasks'
    before = _operational_counts()
    create = _create(key)
    assert client.post(base, json=_create(key, title=' ')).status_code == 422
    assert client.post(base, json=_create(key, subject=' ')).status_code == 422
    assert client.post(base, json=_create(key, device_action='dispatch')).status_code == 422
    with ThreadPoolExecutor(max_workers=2) as workers:
        results = [workers.submit(client.post, base, json=create) for _ in range(2)]
    first = _ok(results[0].result())
    assert first == _ok(results[1].result())
    url = base + '/' + first['id']
    assert client.post(base, json={**create, 'urgent': True}).status_code == 409
    assert client.post(url, json=_command(first, 'accept', note='附带提交')).status_code == 422
    assert client.post(url, json=_command(first, 'accept', step_id='s2')).status_code == 409
    with ThreadPoolExecutor(max_workers=2) as workers:
        results = [workers.submit(client.post, url, json=_command(first, 'accept')) for _ in range(2)]
    pair = [f.result() for f in results]
    assert sorted(response.status_code for response in pair) == [200, 409]
    accepted = next(r.json() for r in pair if r.status_code == 200)
    assert _ok(client.post(base, json=create)) == accepted
    command = _command(accepted, 'advance', note='完成首步')
    with ThreadPoolExecutor(max_workers=2) as workers:
        results = [workers.submit(client.post, url, json=command) for _ in range(2)]
    next_step = _ok(results[0].result())
    assert next_step == _ok(results[1].result())
    assert next_step['current_step_id'] == 's1' and len(next_step['history']) == 1
    assert next_step['status'] == 'pending' and next_step['version'] == 3
    assert client.post(url, json={**command, 'note': '改写'}).status_code == 409
    with Session(engine()) as db:
        assert db.scalar(select(func.count()).select_from(IndustryTaskRequest)) == 3
        db.scalar(select(SetupMaterial)).archived = True
        db.commit()
    assert client.post(url, json=command).status_code == 409
    assert client.post(url, json=_command(next_step, 'accept')).status_code == 409
    assert _ok(client.get(url)) == next_step and _operational_counts() == before


def test_queue_priority_scope_before_paging_and_disallowed_accounts(client, account):
    body = _body(client, branch=True)
    key = body['keys'][0]
    with TestClient(app) as field:
        operator, _, _ = _operator(field, account[2])
        body['bindings']['现场核查人员'] = operator
        frozen = _ok(client.post(URL, json=body))
        base = URL + '/' + frozen['id'] + '/tasks'
        other = _ok(client.post(URL, json={**body, 'request_id': str(uuid4()), 'name': '另一个试用应用'}))
        sibling = URL + '/' + other['id'] + '/tasks'
        ordinary = _ok(client.post(base, json=_create(key, title='日常观测')))
        urgent = _ok(client.post(base, json=_create(key, urgent=True)))
        assert _inbox(client, sibling)['items'] == []
        assert client.get(sibling + '/' + urgent['id']).status_code == 404
        assert client.post(sibling + '/' + urgent['id'], json=_command(urgent, 'accept')).status_code == 404
        assert _inbox(client, base, 'mine', limit=1, business_key=key) == {'items': [urgent], 'has_more': True}
        assert _inbox(client, base, 'mine', limit=1, offset=1) == {'items': [ordinary], 'has_more': False}
        assert _inbox(client, base, 'open', business_key='unknown') == {'items': [], 'has_more': False}
        for params in [{'offset': -1}, {'bucket': 'others'}, {'limit': 0}, {'limit': 51}]:
            assert client.get(base, params=params).status_code == 422
        url = base + '/' + urgent['id']
        accepted = _post(client, url, urgent, 'accept')
        transfer = _post(client, url, accepted, 'advance', note='交现场核实', condition_met=False)
        assert _inbox(client, base, 'mine', limit=1, business_key=key) == {'items': [ordinary], 'has_more': False}
        assert _inbox(client, base, 'open', limit=1)['items'] == [transfer]
        accepted = _post(field, url, transfer, 'accept')
        done = _post(field, url, accepted, 'advance', note='已核实')
        assert _inbox(client, base, limit=1) == {'items': [ordinary], 'has_more': True}
        assert _inbox(client, base, 'completed', limit=1) == {'items': [done], 'has_more': False}
        with Session(engine()) as db:
            membership = db.scalar(select(Membership).where(Membership.user_id == operator,
                                                            Membership.workspace_id == account[2]))
            membership.role = 'viewer'
            db.commit()
        assert field.get(url).status_code == field.get(base).status_code == 403
        assert field.post(base, json=_create(key)).status_code == 403
        assert client.post(base, json=_create(key)).status_code == 409
        assert _ok(client.get(url)) == done

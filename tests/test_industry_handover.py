"""Revocation and resumption across immutable releases, using real sessions."""
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents.api import app
from generic_agents.db import engine
from generic_agents.models import InstanceRelease, Membership, User
from tests.test_industry_preview import URL
from tests.test_industry_tasks import _command, _create, _operator, _photo, _post
from tests.test_industry_versions import _configure, _revise, _rollback
from tests.test_setup_trial import _ok


def _role(workspace, actor, role):
    with Session(engine()) as db, db.begin():
        db.scalar(select(Membership).filter_by(workspace_id=workspace, user_id=actor)).role = role


def _transfer(client, url, actor):
    task, = _ok(client.get(url))['duties']
    return dict(to=actor, request_id=str(uuid4()), role=task['role'],
                token=task['token'], reason='调整值守分工')


def test_handover_after_review_revocation_pins_drafts_and_releases(client, account):
    with TestClient(app) as old, TestClient(app) as new:
        former, _, _ = _operator(old, account[2])
        candidate, _, foreign = _operator(new, account[2])
        body = _configure(client, former)
        first = _ok(client.post(URL, json=body))
        base = URL + '/' + first['id']
        tasks, url = base + '/tasks', base + '/handovers'
        assert _ok(client.get(url))['duties'] == []
        assert new.get(url).status_code == 403
        assert new.get(url, headers={'X-Workspace-ID':foreign}).status_code == 404
        item = _ok(client.post(tasks, json=_create(body['keys'][0], release_id=first['release_id'])))
        path = tasks + '/' + item['id']
        for note in ['范围已核实', '现场经办确认']:
            signed = _post(client, path, item, 'accept')
            item = _post(client, path, signed, 'advance', note=note)
        accepted = _post(old, path, item, 'accept')
        saved = _ok(_photo(old, path, accepted))['id']
        from io import BytesIO
        from PIL import Image
        file = BytesIO()
        Image.new('RGB',(80,40),'blue').save(file,'PNG')
        unsaved = _ok(old.post(path+'/photos', params={'step_id':accepted['current_step_id'],
                      'version':accepted['version']}, files={'file':('field.png',file.getvalue(),'image/png')}))['id']
        draft = _post(old, path, accepted, 'save', note='留存核实意见', attachment_ids=[saved])
        second = _ok(client.post(URL, json=_revise(client, body, first)))
        with Session(engine()) as db:
            frozen = {r['release_id']: db.get(InstanceRelease, r['release_id']).data for r in (first,second)}
        _role(account[2], former, 'viewer')
        assert old.post(path, json=_command(draft, 'advance')).status_code == 403
        payload = _transfer(client, url, candidate)
        assert new.post(url, json=payload).status_code == 403
        assert client.post(url, json={**payload, 'to':body['bindings']['核查员']}).status_code == 422
        status = _ok(client.post(url, json=payload))
        assert status['reopened'] == status['open'] == 1
        engine().dispose()
        assert _ok(client.post(url, json=payload)) == status
        assert client.post(url, json={**payload, 'reason':'改变申请'}).status_code == 409
        assert _ok(client.get(url))['recent'][0]['reason'] == payload['reason']
        _role(account[2], former, 'operator')
        assert old.get(path).status_code == 404
        assert old.get(base).status_code == 404
        assert _ok(new.get(base))['roles']['审核员']['user_id'] == candidate
        reopened = _ok(new.get(path))
        assert reopened['release_id'] == first['release_id'] and reopened['status'] == 'pending'
        assert reopened['history'] == draft['history']
        photo = path + '/photos/' + saved
        assert not reopened['note'] and reopened['attachment_ids'] == []
        assert new.get(photo).status_code == 404
        assert new.post(path, json=_command(draft, 'advance')).status_code == 409
        resumed = _post(new, path, reopened, 'accept')
        assert resumed['note'] == '留存核实意见' and resumed['attachment_ids'] == [saved]
        assert new.get(photo).status_code == 200
        assert new.get(path+'/photos/'+unsaved).status_code == 404
        assert new.post(path, json=_command(resumed,'save',attachment_ids=[unsaved])).status_code == 422
        archived = _post(new, path, resumed, 'advance', note='已独立复查')
        assert archived['status'] == 'completed' and client.get(photo).status_code == 200
        restored = _ok(client.post(base+'/restore', json=_rollback(second, first)))
        assert restored['roles']['审核员']['user_id'] == candidate
        with Session(engine()) as db:
            for rid, snapshot in frozen.items():
                assert db.get(InstanceRelease, rid).data == snapshot


def test_cannot_grant_revoked_role_from_stale_preview_or_transfer_a_source(client, account):
    from tests.test_industry_observation import _sources

    with TestClient(app) as old, TestClient(app) as new:
        former, _, _ = _operator(old, account[2])
        candidate, _, _ = _operator(new, account[2])
        body = _configure(client, former)
        release = _ok(client.post(URL, json=body))
        base = URL + '/' + release['id']
        url = base + '/handovers'
        _, grants, grant, _ = _sources(client, release)
        _ok(client.put(grants, json=grant))
        with Session(engine()) as db, db.begin():
            db.get(User, former).active = False
        payload = _transfer(client, url, candidate)
        assert _ok(client.get(url))['blockers'] == ['监测来源']
        assert client.post(url, json=payload).status_code == 409
        _ok(client.put(grants, json={**grant,'bound':False,'version':1}))
        _role(account[2], candidate, 'viewer')
        assert client.post(url, json=payload).status_code == 409
        assert _ok(client.get(base))['roles']['审核员']['user_id'] == former
        _role(account[2], candidate, 'operator')
        _ok(client.post(url, json=_transfer(client,url,candidate)))
        assert not _ok(client.get(grants))['grants'][0]['bound']


def test_prior_signer_cannot_become_reviewer_after_two_handovers(client, account):
    with TestClient(app) as first, TestClient(app) as old, TestClient(app) as new:
        signed_by, username, _ = _operator(first, account[2])
        reviewer, _, _ = _operator(old, account[2])
        replacement, _, _ = _operator(new, account[2])
        body = _configure(client, reviewer)
        owner = body['bindings']['核查员']
        body['bindings']['核查员'] = signed_by
        one = _ok(client.post(URL, json=body))
        two = _ok(client.post(URL, json=_revise(client, body, one)))
        base = URL + '/' + one['id']
        url = base + '/handovers'
        item = _ok(client.post(base+'/tasks', json=_create(body['keys'][0], release_id=two['release_id'])))
        path = base + '/tasks/' + item['id']
        item = _post(first, path, item, 'accept')
        item = _post(first, path, item, 'advance', note='界外有变化', condition_met=True)
        item = _post(first, path, item, 'accept')
        photo = _ok(_photo(first, path, item))['id']
        _post(first, path, item, 'advance', note='现场已核实', attachment_ids=[photo])
        _role(account[2], signed_by, 'viewer')
        _ok(client.post(url, json=_transfer(client, url, owner)))
        _role(account[2], signed_by, 'operator')
        _role(account[2], reviewer, 'viewer')
        response = client.post(url, json=_transfer(client, url, signed_by))
        assert response.status_code == 422 and '已签署' in response.json()['detail']
        _ok(client.post(url, json=_transfer(client, url, replacement)))
        item = _post(new, path, _ok(new.get(path)), 'accept')
        assert _ok(new.get(path))['return_to']['role'] == '核查员'
        item = _post(new, path, item, 'return', note='补拍界桩')
        assert first.get(path).status_code == 404
        item = _post(client, path, item, 'accept')
        assert item['history'][1]['username'] == username
        assert item['history'][1]['attachment_ids'] == [photo]


def test_revocation_only_blocks_tasks_requiring_the_missing_role(client, account):
    from tests.test_forest_workflows import CANDIDATES, DRAFT, _answers, _generate

    with TestClient(app) as former:
        lost, _, _ = _operator(former, account[2])
        _, flows, body = _generate(client, lost)
        owner = body['bindings']['业务负责人']
        draft = _ok(client.get(DRAFT))
        selected = [flows['risk'], flows['response']]
        config = draft['configuration']
        for business in selected:
            steps = config['flows'][business['name']]['steps']
            for step in steps:
                step.update(agent='人工确认', role='值班员')
            if business['key'] == flows['response']['key']:
                steps[-1]['role'] = '应急复核员'
        draft = _ok(client.put(DRAFT, json={'revision': draft['revision'], 'configuration': config}))
        for business in selected:
            draft = _ok(client.post(CANDIDATES + '/content-review', json=dict(
                revision=draft['revision'], business=business['name'], action='confirm')))['draft']
        release = _ok(client.post(URL, json=dict(request_id=str(uuid4()), name='联防值守', domain='林业',
            revision=draft['revision'], keys=[b['key'] for b in selected], confirm_manual=True,
            execution='agents', bindings={'值班员': owner, '应急复核员': lost})))
        base = URL + '/' + release['id']
        tasks = base + '/tasks'
        risk, response = selected
        open_work = _ok(client.post(tasks, json=_create(risk['key'])))
        path = tasks + '/' + open_work['id']
        in_progress = _post(client, path, open_work, 'accept')
        blocked = _ok(client.post(tasks, json=_create(response['key'])))
        _role(account[2], lost, 'viewer')
        # The disabled reviewer is four steps away. The entire affected
        # business must stop, even for its still-active first signer.
        assert client.post(tasks, json=_create(response['key'])).status_code == 409
        assert client.post(tasks+'/'+blocked['id'], json=_command(blocked, 'accept')).status_code == 409
        opt = _ok(client.get(base+'/automation'))
        assert client.post(base+'/automation', json=dict(enabled=True, revision=opt['revision'])).status_code == 409
        proof = _ok(_photo(client, path, in_progress))['id']
        signed = _post(client, path, in_progress, 'advance', note='已核对预警',
                       answers=_answers(risk, 0), attachment_ids=[proof])
        assert signed['history'][0]['attachment_ids'] == [proof]
        fresh = _ok(client.post(tasks, json=_create(risk['key'], title='北坡火险预判')))
        accepted = _post(client, tasks+'/'+fresh['id'], fresh, 'accept')
        assert accepted['status'] == 'in_progress'
        assert len(_ok(client.get(base+'/handovers'))['duties']) == 1

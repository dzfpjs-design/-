"""One local proposal, one human reviewer, no operational side effects."""
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from generic_agents.api import app
from generic_agents.db import engine
from generic_agents.models import (Audit, Capability, CloudCall, DomainInstance, InstanceRelease,
                                   Job, Membership, SetupMaterial, Task, User, Workspace)
from generic_agents.security import password_hash
from generic_agents.setup_trial_models import CandidateTrial
from generic_agents.worker import process_once
from tests.test_native_report_reading_pure import doc, p


def _ok(reply):
    assert reply.status_code in (200, 201), reply.text[:200]
    return reply.json()


def _fixture(client, *, confirm=True, changed=False, branch=False, opening=None):
    first = p('收到异常时，组织人员核查。')
    if changed:
        first = '<w:p><w:r><w:t>收到异常时，组织人员核查。</w:t></w:r><w:r><w:noBreakHyphen/></w:r></w:p>'
    evidence = p(opening) if opening else first + p('分析核查材料。') + p('安排人员复核。')
    content = doc(p('2.1 应用场景') + p('①异常复核') + evidence + '<w:p><w:txbxContent/></w:p>')
    saved, c = _adopt_material(client, content, expected_status='needs_input')
    if branch:
        flow = saved['configuration']['flows'][c['name']]
        flow['steps'][0].update(condition='有现场资料', elseId='s2')
        saved = _ok(client.put('/api/setup/draft', json={
            'revision': saved['revision'], 'configuration': saved['configuration']}))
    if confirm:
        saved = _ok(client.post('/api/setup/candidates/content-review', json={
            'revision': saved['revision'], 'business': c['name'], 'action': 'confirm'}))['draft']
    return '/api/setup/candidates/' + c['key'] + '/trial', saved['revision']


def _adopt_material(client, content, *, expected_status):
    uploaded = _ok(client.post('/api/setup/materials', files={'file': ('测试.docx', content)}))
    assert process_once(uploaded['job_id'])
    m = _ok(client.get('/api/setup/materials/' + uploaded['id']))
    assert m['status'] == expected_status
    pin = {k: m[k] for k in ['id', 'hash', 'version', 'engine']}
    result = _ok(client.post('/api/setup/candidates/from-material', json=pin))
    bundle = result['bundle']
    c = _ok(client.post('/api/setup/candidates/preview', json=bundle))['candidates'][0]
    revision = _ok(client.get('/api/setup/draft'))['revision']
    draft = _ok(client.post('/api/setup/candidates', json={'revision': revision, 'bundle': bundle}))
    config = draft['configuration']
    config['materials'] = [{**pin, 'name': m['name']}]
    config['businesses'] = [c['name']]
    config['scenarioGroups'] = result['groups']
    config['flows'][c['name']] = {
        'candidateKey': c['key'], 'trigger': c['trigger'], 'output': c['output'],
        'inferenceReason': c['inference_reason'], 'citations': c['citations'],
        'candidateUnresolvedSources': [], 'confirmedAt': None, 'confirmedSignature': None,
        'steps': [{'id': f's{n}', 'candidateKey': step['key'], 'name': step['name'],
                   'purpose': step['purpose'], 'role': step['role'], 'agent': step['agent'],
                   'output': step['output'], 'condition': step['condition'], 'nextId': step['next_key'],
                   'elseId': step['else_key'], 'citations': step['citations'],
                   'inferenceReason': step['inference_reason'], 'candidateUnresolvedSources': []}
                  for n, step in enumerate(c['steps'])]}
    saved = _ok(client.put('/api/setup/draft', json={'revision': draft['revision'], 'configuration': config}))
    return saved, c


def _command(revision, trial=None, action='start', **kw):
    return dict(action=action, revision=revision, version=trial['version'] if trial else 0,
                trial_id=trial['id'] if trial else None, step_id=trial['current_step_id'] if trial else None,
                request_id=str(uuid4()), **kw)


def _counts():
    with Session(engine()) as db:
        return [db.scalar(select(func.count()).select_from(m))
                for m in (Capability, DomainInstance, InstanceRelease, Task, Job, CloudCall)]


def test_restore_branch_replay_and_no_real_work(client):
    url, rev = _fixture(client, branch=True)
    before = _counts()
    draft = _ok(client.get('/api/setup/draft'))
    assert _ok(client.get(url, params={'revision': rev}))['trial'] is None
    trial = _ok(client.post(url, json=_command(rev)))['trial']
    assert trial['version'] == 1 and trial['current_step_id'] == 's0'
    assert _ok(client.post(url, json=_command(rev)))['trial']['id'] == trial['id']
    assert client.post(url, json=_command(rev, trial, 'advance', note='缺少选择')).status_code == 422
    save = _command(rev, trial, 'save', note='待现场补充', condition_met=False)
    saved = _ok(client.post(url, json=save))['trial']
    engine().dispose()
    assert saved == _ok(client.get(url, params={'revision': rev}))['trial']
    assert saved['condition_met'] is False and saved['note'] == '待现场补充'
    assert client.post(url, json={**save, 'note': '不同内容'}).status_code == 409
    submit = _command(rev, saved, 'advance', note=saved['note'], condition_met=False)
    moved = _ok(client.post(url, json=submit))['trial']
    assert moved == _ok(client.post(url, json=submit))['trial'] == _ok(client.post(url, json=save))['trial']
    assert moved['current_step_id'] == 's2'
    assert moved['condition_met'] is None and moved['note'] == ''
    assert len(moved['history']) == 1 and moved['history'][0]['condition_met'] is False
    assert client.post(url, json=_command(rev, saved, 'advance', note='并发修改', condition_met=True)).status_code == 409
    assert client.post(url, json=_command(rev, moved, 'advance', note='  ')).status_code == 422
    assert client.post(url, json=_command(rev, moved, 'save', note='a\x00b')).status_code == 422
    assert client.post(url, json=_command(rev, moved, 'advance', note='x', condition_met=True)).status_code == 422
    completed = _ok(client.post(url, json=_command(rev, moved, 'advance', note='现场已核查')))['trial']
    assert completed['status'] == 'completed' and completed['current_step_id'] is None
    assert client.post(url, json=_command(rev, completed, 'save', note='修改终态')).status_code == 409
    assert completed == _ok(client.get(url, params={'revision': rev}))['trial']
    assert _ok(client.get('/api/setup/draft')) == draft
    assert _counts() == before
    with Session(engine()) as db:
        assert db.scalar(select(func.count()).select_from(CandidateTrial)) == 1
        audits = db.scalars(select(Audit).where(Audit.action.like('setup.trial.%'))).all()
        assert len(audits) == 4 and all('现场' not in str(a.data) for a in audits)


def test_draft_version_may_advance_but_confirmed_content_must_still_match(client):
    url, rev = _fixture(client)
    trial = _ok(client.post(url, json=_command(rev)))['trial']
    draft = _ok(client.get('/api/setup/draft'))
    draft['configuration']['instanceProfile']['name'] = '修改标题'
    updated = _ok(client.put('/api/setup/draft', json={
        'revision': rev, 'configuration': draft['configuration']}))
    assert updated['revision'] > rev
    assert _ok(client.get(url, params={'revision': rev}))['trial'] == trial
    assert _ok(client.get(url, params={'revision': updated['revision']}))['trial'] == trial
    updated['configuration']['flows']['异常复核']['steps'][0]['purpose'] = '检查补充资料'
    changed = _ok(client.put('/api/setup/draft', json={
        'revision': updated['revision'], 'configuration': updated['configuration']}))
    assert client.post(url, json=_command(rev, trial, 'save', note='已失效')).status_code == 409
    assert client.get(url, params={'revision': changed['revision']}).status_code == 409


def test_unconfirmed_and_untrusted_actions_are_not_trial_inputs(client):
    url, rev = _fixture(client, confirm=False)
    assert client.post(url, json=_command(rev)).status_code == 409
    assert client.post(url, json=_command(rev, action='approve')).status_code == 422
    assert client.post(url, json=_command(rev, executor='发通知')).status_code == 422
    assert client.get(url, params={'revision': rev}).status_code == 409


def test_material_change_blocks_even_saved_receipts(client):
    url, rev = _fixture(client)
    start = _command(rev)
    _ok(client.post(url, json=start))
    with Session(engine()) as db:
        source = db.scalar(select(SetupMaterial))
        source.archived = True
        db.commit()
    assert client.get(url, params={'revision': rev}).status_code == 409
    assert client.post(url, json=start).status_code == 409


def test_changed_revision_text_rejected(client):
    url, rev = _fixture(client, changed=True)
    assert client.post(url, json=_command(rev)).status_code == 409


def test_scope_same_workspace_private_other_role_forbidden(client, account):
    url, rev = _fixture(client)
    first = _ok(client.post(url, json=_command(rev)))['trial']
    password = uuid4().hex
    with Session(engine()) as db:
        user = User(username='operator-' + uuid4().hex, password_hash=password_hash(password))
        ws = Workspace(name='用户的另一工作区')
        db.add_all([user, ws]); db.flush()
        username = user.username
        other_id = ws.id
        role = Membership(workspace_id=account[2], user_id=user.id, role='operator')
        db.add_all([role, Membership(workspace_id=other_id, user_id=user.id, role='admin')])
        db.flush()
        role_id = role.id
        db.commit()
    with TestClient(app) as other:
        login = _ok(other.post('/api/login', json={'username': username, 'password': password}))
        other.headers.update({'X-CSRF-Token': login['csrf_token'], 'X-Workspace-ID': account[2]})
        assert _ok(other.get(url, params={'revision': rev}))['trial'] is None
        assert other.post(url, json=_command(rev, first, 'save', note='越权')).status_code == 409
        assert _ok(other.post(url, json=_command(rev)))['trial']['id'] != first['id']
        other.headers['X-Workspace-ID'] = other_id
        assert other.get(url, params={'revision': rev}).status_code == 409
        other.headers['X-Workspace-ID'] = account[2]
        with Session(engine()) as db:
            db.get(Membership, role_id).role = 'viewer'
            db.commit()
        assert other.get(url, params={'revision': rev}).status_code == 403
        assert other.post(url, json=_command(rev)).status_code == 403


def test_double_click_runs_one_transition(client):
    url, rev = _fixture(client, branch=True)
    start = _ok(client.post(url, json=_command(rev)))['trial']
    command = _command(rev, start, 'advance', note='测试', condition_met=True)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(client.post, url, json=command) for _ in range(2)]
    results = [_ok(f.result())['trial'] for f in futures]
    assert results[0] == results[1] and len(results[0]['history']) == 1
    assert results[0]['current_step_id'] == 's1' and results[0]['version'] == 2

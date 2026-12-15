"""A synthetic DOCX goes through the same setup, review and task APIs as a user."""
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from generic_agents.api import app
from generic_agents.db import engine
from generic_agents.worker import process_once
from tests.test_forest_response import VALID
from tests.test_industry_preview import URL, _operational_counts
from tests.test_industry_tasks import _command, _create, _inbox, _operator, _post
from tests.test_native_report_reading_pure import doc, p
from tests.test_setup_trial import _ok


# These are invented requirements, not a report excerpt. Only the domain
# vocabulary identifies the forestry extension to the generic extractor.
PARAGRAPHS = [
    '3.1 系统架构', '测试站点以值班室为中心记录日常演练和交接意见。',
    '3.2 业务场景设计', '（1）专业场景配置',
    '①森林防火协同防控', '演练纲要。包括火险预判和应急处置辅助决策两项功能。',
    '火险预判使用训练气象卡，拟定周末加岗计划。',
    '应急处置辅助决策核对演练签到表和模拟道路阻断情况，形成交班便签。',
    '②林业政务与林长制业务', '提供公文档案辅助处理和多主体协同两项功能。',
    '公文档案辅助处理根据练习册整理核验单，按学员组别归档。',
    '多主体协同记录甲队乙队互相核查的意见与回执。',
    '3.3 投资概算', '①设备清单', '采购演练用纸和文件夹。',
]

CANDIDATES = '/api/setup/candidates'
DRAFT = '/api/setup/draft'


def _flow(item):
    ids = {step['key']: f"step-{i}" for i, step in enumerate(item['steps'])}
    return dict(candidateKey=item['key'], trigger=item['trigger'], output=item['output'],
                inferenceReason=item['inference_reason'], citations=item['citations'],
                candidateUnresolvedSources=item['unresolved_sources'], confirmedAt=None, confirmedSignature=None,
                steps=[dict(id=ids[s['key']], candidateKey=s['key'], name=s['name'], role=s['role'],
                            purpose=s['purpose'], agent=s['agent'], output=s['output'], condition=s['condition'],
                            nextId=ids.get(s['next_key'], s['next_key']), elseId=ids.get(s['else_key'], s['else_key']),
                            citations=s['citations'], inferenceReason=s['inference_reason'],
                            candidateUnresolvedSources=s['unresolved_sources']) for s in item['steps']])


def _generate(client, operator_id):
    # Text in floating boxes is not trusted. The user must approve only
    # proposals supported by unique paragraphs in the ordinary body.
    raw = doc(''.join(p(line) for line in PARAGRAPHS) + '<w:p><w:txbxContent/></w:p>')
    uploaded = _ok(client.post('/api/setup/materials', files={'file': ('演练需求.docx', raw)}))
    assert process_once(uploaded['job_id'])
    material = _ok(client.get('/api/setup/materials/' + uploaded['id']))
    assert material['status'] == 'needs_input'
    pin = {key: material[key] for key in ('id', 'version', 'hash', 'engine')}
    proposal = _ok(client.post(CANDIDATES + '/from-material', json=pin))
    assert [group['name'] for group in proposal['groups']] == ['森林防火协同防控', '林业政务与林长制业务']
    bundle = proposal['bundle']
    items = _ok(client.post(CANDIDATES + '/preview', json=bundle))['candidates']
    assert [item['name'] for item in items] == ['火险预判', '应急处置辅助决策', '公文档案辅助处理', '多主体协同']
    revision = _ok(client.get(DRAFT))['revision']
    draft = _ok(client.post(CANDIDATES, json={'revision': revision, 'bundle': bundle}))
    config = draft['configuration']
    config.update(materials=[{**pin, 'name': material['name']}], scenarioGroups=proposal['groups'],
                  businesses=[item['name'] for item in items],
                  flows={item['name']: _flow(item) for item in items})
    draft = _ok(client.put(DRAFT, json={'revision': draft['revision'], 'configuration': config}))
    admin_id = next(member['id'] for member in _ok(client.get('/api/instances/members')) if member['role'] == 'admin')
    body = dict(request_id=str(uuid4()), name='演练协作站', domain='林业', confirm_manual=True,
                keys=[i['key'] for i in items],
                bindings={'业务负责人': admin_id, '资料核对人员': admin_id, '观测核对人员': operator_id,
                          '防火值班负责人': admin_id, '应急值班负责人': admin_id, '督办审核人员': operator_id,
                          '协同事项负责人': admin_id})
    for item in items:
        if item == items[-1]:
            assert client.post(URL, json={**body, 'revision': draft['revision']}).status_code == 409
            assert _ok(client.get(URL)) == []
        draft = _ok(client.post(CANDIDATES + '/content-review', json={
            'revision': draft['revision'], 'business': item['name'], 'action': 'confirm'}))['draft']
    body['revision'] = draft['revision']
    frozen = _ok(client.post(URL, json=body))
    assert frozen['source']['id'] == pin['id'] and frozen['source']['hash'] == pin['hash']
    assert frozen['source']['version'] == pin['version'] and frozen['source']['status'] == 'needs_input'
    flows = {biz['sheet']['code']: biz for biz in frozen['businesses']}
    assert set(flows) == {'risk', 'response', 'document', 'joint'}
    for business in flows.values():
        assert business['review']['actor_id'] == admin_id
        assert any(c['quote'].startswith(business['name']) for c in business['citations'])
        assert all(c['material_id'] == pin['id'] and c['block_id'] and c['quote'] in PARAGRAPHS
                   for c in business['citations'])
        # The source motivates the business. Inferred actions are not quotes.
        assert all(not step['citations'] for step in business['steps'])
        assert len(business['steps']) == len(business['sheet']['fields']) == 4
    return frozen, flows, body


@pytest.fixture
def workflow(client, account):
    with TestClient(app) as staff:
        operator, _, foreign = _operator(staff, account[2])
        frozen, flows, body = _generate(client, operator)
        yield staff, foreign, frozen, flows, body


def _task(flow, **extra):
    return _create(flow['key'], title=flow['name'] + '演练', subject='甲组演练点', description='演练场次甲', **extra)


def _answers(flow, index):
    inputs = VALID[flow['sheet']['code']]
    return {f['key']: inputs[f['key']] for f in flow['sheet']['fields'][index] if f['key'] in inputs}


def _query(row, answers):
    return {'version': row['version'], 'step_id': row['current_step_id'], 'answers': answers}


def _finish(url, row, flow, actors):
    for i in range(len(row['history']), len(flow['steps'])):
        step = flow['steps'][i]
        assert row['current_step_id'] == step['id']
        actor = actors[step['role']]
        row = _post(actor, url, row, 'accept')
        answers = _answers(flow, i)
        query = _query(row, answers)
        advice = _ok(actor.post(url + '/suggestion', json=query))
        assert advice['version'] == row['version'] and advice['suggestion']
        row = _post(actor, url, row, 'advance', note=f"练习组已核对{step['name']}", answers=answers)
        latest = row['history'][-1]
        assert latest['answers'] == answers and latest['suggestion'] == advice['suggestion']
        assert latest['role'] == step['role'] and 'user_id' not in latest
    assert row['status'] == 'completed'
    return row


def test_reviewed_docx_to_cross_team_response_and_linked_archive(client, workflow):
    staff, _, frozen, flows, _ = workflow
    actors = {role: staff if role in ('观测核对人员', '督办审核人员') else client for role in frozen['roles']}
    base = f"{URL}/{frozen['id']}/tasks"
    before = _operational_counts()
    response = flows['response']
    first = _ok(client.post(base, json=_task(response, urgent=True)))
    url = base + '/' + first['id']
    assert client.post(url, json=_command(first, 'accept')).status_code == 403
    accepted = _post(staff, url, first, 'accept')
    partial = {'site_report': '签收人临时记录，尚未确认'}
    saved = _post(staff, url, accepted, 'save', answers=partial, note='私人草稿')
    engine().dispose()
    assert _ok(staff.get(URL + '/' + frozen['id'])) == frozen
    draft = _ok(staff.get(url))
    assert draft['answers'] == partial and draft['note'] == '私人草稿'
    assert draft['version'] == saved['version']
    masked = _ok(client.get(url))
    assert 'answers' not in masked and not masked['note'] and not masked['history']
    assert partial['site_report'] not in str(_inbox(client, base))
    assert client.post(url + '/suggestion', json=_query(saved, partial)).status_code == 403
    assert staff.post(url + '/suggestion', json=_query(saved, partial)).status_code == 422
    answers = _answers(response, 0)
    assert staff.post(url + '/suggestion', json=_query(accepted, answers)).status_code == 409
    reply = staff.post(url + '/suggestion', json=_query(saved, answers))
    assert 'no-store' in reply.headers['cache-control']
    assert '立即' in _ok(reply)['suggestion']
    assert _ok(staff.get(url)) == draft  # Asking for advice never submits or replaces the draft.
    saved = _post(staff, url, saved, 'save', answers=answers, note='第一步已核对')
    engine().dispose()
    first_done = _post(staff, url, saved, 'advance')
    assert first_done['history'][0]['answers'] == answers
    assert first_done['history'][0]['suggestion'] == reply.json()['suggestion']
    assert partial['site_report'] not in str(_ok(client.get(url)))
    assert 'answers' not in _ok(staff.get(url))
    closed = _finish(url, first_done, response, actors)
    assert '道路受阻' in closed['history'][1]['suggestion']
    child = _task(flows['document'], parent_id=first['id'])
    linked = _ok(client.post(base, json=child))
    assert _ok(client.post(base, json=child))['id'] == linked['id']
    child_url = base + '/' + linked['id']
    archived = _finish(child_url, linked, flows['document'], actors)
    assert '草稿' in archived['history'][2]['suggestion']
    assert archived['due_at'] == VALID['document']['due_at']
    engine().dispose()
    parent_detail = _ok(staff.get(url))
    child_detail = _ok(client.get(child_url))
    assert child_detail['parent']['id'] == first['id']
    assert child_detail['parent']['result'] == closed['history'][-1]['note']
    assert [item['id'] for item in parent_detail['children']] == [linked['id']]
    assert parent_detail['children'][0]['stage'] == '已归档'
    assert child_detail['history'] == archived['history']
    assert _operational_counts() == before


def test_app_workspace_and_follow_up_boundaries(client, account, workflow):
    staff, foreign, frozen, flows, request = workflow
    base = f"{URL}/{frozen['id']}/tasks"
    first = _ok(client.post(base, json=_task(flows['response'])))
    url = base + '/' + first['id']
    joint = _task(flows['joint'], parent_id=first['id'])
    assert client.post(base, json=joint).status_code == 422  # No submitted record yet.
    accepted = _post(staff, url, first, 'accept')
    pending = _post(staff, url, accepted, 'advance', answers=_answers(flows['response'], 0), note='已核实')
    handling = _post(client, url, pending, 'accept')
    wrong = {**_answers(flows['response'], 1), 'crew': '2.5'}
    assert client.post(url + '/suggestion', json=_query(handling, wrong)).status_code == 422
    assert client.post(url, json=_command(handling, 'advance', answers=wrong, note='核对')).status_code == 422
    assert _ok(client.get(url))['version'] == handling['version']
    assert staff.post(base, json=joint).status_code == 403
    invalid = _task(flows['risk'], parent_id=first['id'])
    assert client.post(base, json=invalid).status_code == 422
    another = _ok(client.post(URL, json={**request, 'request_id': str(uuid4()), 'name': '独立演练站'}))
    other_base = f"{URL}/{another['id']}/tasks"
    assert client.post(other_base, json=joint).status_code == 404
    assert client.get(other_base + '/' + first['id']).status_code == 404
    assert _ok(client.get(url))['children'] == []
    linked = _ok(client.post(base, json=joint))
    assert _ok(staff.get(base + '/' + linked['id']))['parent']['id'] == first['id']
    with TestClient(app) as observer:
        _operator(observer, account[2])
        assert observer.get(url).status_code == 404
        assert observer.post(url + '/suggestion', json=_query(handling, wrong)).status_code == 404
    staff.headers['X-Workspace-ID'] = foreign
    assert staff.get(url).status_code == 404
    assert staff.post(base, json=_task(flows['joint'])).status_code == 404

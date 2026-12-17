"""Publish one synthetic forestry source, then use its signed-in application and workers."""
from collections import Counter
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents.api import app
from generic_agents.db import engine
from generic_agents.industry_automation import IndustryWork
from generic_agents.industry_worker import process_app
from generic_agents.worker import process_once
from tests.test_forest_ecology import EXAMPLES
from tests.test_forest_operations import VALID as PRODUCTION
from tests.test_forest_response import VALID as RESPONSE
from tests.test_forest_workflows import CANDIDATES, DRAFT, _flow
from tests.test_industry_preview import URL
from tests.test_industry_tasks import _create, _operator, _photo, _post
from tests.test_native_report_reading_pure import doc, p
from tests.test_setup_trial import _ok

SOURCE = [
    '3.1 系统架构', '林区平台汇集观测、经营作业记录和各岗位签收意见。',
    '3.2 业务场景设计', '（1）专业场景配置',
    '①森林资源智能巡护与违法图斑监管', '核对巡护范围与已批准作业，现场核实图斑变化后提交处理意见。',
    '②森林防火协同防控', '包括火险预判、火情识别与二次核验、应急处置辅助决策和台风灾后评估四项功能。',
    '火险预判核对风力、植被、道路和巡护记录。',
    '火情识别与二次核验综合视频、传感器等多源线索。达到告警条件时，立即通知值班人员签收。同步安排人员现场核查。',
    '应急处置辅助决策结合人员和装备缺口、道路通行情况拟定建议。',
    '台风灾后评估核对地块灾损面积和受损设施，提出修复建议。',
    '③森林病虫害监测预警', '结合林木受害情况、采样鉴别结果与复核意见跟踪防治效果。',
    '④生物多样性监测', '归集监测点位和调查记录，复核物种与生境。',
    '⑤森林经营与碳汇测算', '提供森林培育和碳汇计量两项功能。',
    '森林培育结合灾损和样地调查资料确定经营安排。',
    '碳汇计量按照相同测算方法比较两期碳储量。',
    '⑥林业政务与林长制业务', '提供公文档案辅助处理和多主体协同两项功能。',
    '公文档案辅助处理根据签审意见归集业务单据。',
    '多主体协同同步跨单位交接和回执记录。',
    '（2）生产作业应用场景',
    '①造林种草作业', '按地块修复计划安排生产作业并核实验收结果。',
    '②抚育采伐作业', '核对作业计划、现场作业范围和验收意见。',
    '③林果采收作业', '依据果实成熟度、设备检查情况安排采收。',
    '④机械库与装备管理', '记录设备领用、使用情况、归还与维修情况。',
    '3.3 投资概算', '按年度核算材料费。',
]
CODES = ('patrol', 'risk', 'smoke', 'response', 'storm', 'pest', 'wildlife', 'tending',
         'carbon', 'document', 'joint', 'planting', 'harvest', 'fruit', 'equipment')


def _publish(client, operator_id):
    material = _ok(client.post('/api/setup/materials', files={
        'file': ('林区业务需求.docx', doc(''.join(p(line) for line in SOURCE)))}))
    assert process_once(material['job_id'])
    source = _ok(client.get('/api/setup/materials/' + material['id']))
    pin = {key: source[key] for key in ('id', 'version', 'hash', 'engine')}
    proposal = _ok(client.post(CANDIDATES + '/from-material', json=pin))
    bundle = proposal['bundle']
    items = _ok(client.post(CANDIDATES + '/preview', json=bundle))['candidates']
    assert len(items) == len(CODES), [i['name'] for i in items]
    revision = _ok(client.get(DRAFT))['revision']
    draft = _ok(client.post(CANDIDATES, json={'revision': revision, 'bundle': bundle}))
    config = draft['configuration']
    config.update(materials=[{**pin, 'name': source['name']}], scenarioGroups=proposal['groups'],
                  businesses=[i['name'] for i in items], flows={i['name']: _flow(i) for i in items})
    draft = _ok(client.put(DRAFT, json={'revision': draft['revision'], 'configuration': config}))
    for item in items:
        draft = _ok(client.post(CANDIDATES + '/content-review', json={
            'revision': draft['revision'], 'business': item['name'], 'action': 'confirm'}))['draft']
    owner = _ok(client.get('/api/me'))['user_id']
    field_roles = {'护林员', '值班人员', '现场核查人员', '森保技术人员', '现场负责人', '现场经办人', '质量核验员'}
    bindings = {s['role']: operator_id if s['role'] in field_roles else owner
                for item in items for s in item['steps'] if s['agent'] == '人工确认'}
    release = _ok(client.post(URL, json=dict(
        revision=draft['revision'], request_id=str(uuid4()), name='林区综合工作台', domain='林业',
        confirm_manual=True, execution='agents', keys=[item['key'] for item in items], bindings=bindings)))
    assert release['execution'] == 'agents'
    assert {b['sheet']['code'] for b in release['businesses']} == set(CODES)
    return release


def _answers(flow, index):
    code = flow['sheet']['code']
    if code in EXAMPLES:
        return EXAMPLES[code][index]
    if code == 'smoke':
        return {}
    values = (PRODUCTION | RESPONSE)[code]
    return {f['key']: values[f['key']] for f in flow['sheet']['fields'][index] if f['key'] in values}


def _complete(client, staff, release, code, subject, *, parent_id=None, object_ref=None):
    flow = next(b for b in release['businesses'] if b['sheet']['code'] == code)
    tasks = URL + '/' + release['id'] + '/tasks'
    ws = _ok(client.get('/api/me'))['workspace_id']
    body = _create(flow['key'], title=subject + ' · ' + flow['name'], subject=subject,
                   description=flow['trigger'], release_id=release['release_id'], parent_id=parent_id, object_ref=object_ref)
    row = _ok(client.post(tasks, json=body))
    path = tasks + '/' + row['id']
    expected = [_answers(flow, i) for i in range(len(flow['steps']))]
    for i, step in enumerate(flow['steps']):
        row = _ok(client.get(path))
        assert row['current_step_id'] == step['id'], (code, i)
        automatic = step['agent'] != '人工确认'
        if not i and parent_id:
            inherited = row['object_record']['suggested']
            if code == 'tending':
                assert '倒伏15株' in inherited['history'] and '冲毁0.35公顷' in inherited['history']
                assert 'goal' not in inherited and RESPONSE['storm']['repair_owner'] in inherited['history']
            if code == 'planting':
                assert not {'plan_ref', 'scope'}.intersection(inherited)
                plan = row['object_record']['source_plan']
                assert plan['title'] == row['parent']['title']
                assert plan['assignment'] == EXAMPLES['tending'][-1]['assignment']
            expected[i] = {**expected[i], **inherited}
        data = expected[i]
        if automatic:
            assert row['automation']['state'] == 'queued'
            assert process_app(ws, release['id'])
            row = _ok(client.get(path))
            if row['current_step_id'] != step['id']:
                continue
            assert row['automation']['state'] == 'needs_input', (code, i, row['automation'])
        actor = client if row['can_handle'] else staff
        extra = {}
        if parent_id or object_ref:
            assert row['object_record']['origin_token']
            extra['origin_token'] = row['object_record']['origin_token']
        if code == 'smoke':
            stage = row['coordination']['stage']
            if stage == 'observe':
                extra['findings'] = {'camera': 'clear'}
            elif stage == 'field':
                extra['findings'] = {'field': 'clear'}
            elif stage == 'decide':
                extra['evidence_token'] = row['incident_evidence']['token']
                extra['fire_action'] = 'exclude'
        elif data:
            extra['answers'] = data
        accepted = _post(actor, path, row, 'accept')
        if code == 'wildlife' and i == 2:
            extra['attachment_ids'] = [_ok(_photo(actor, path, accepted))['id']]
        note = step['output'] + '已核对'
        if i == len(flow['steps']) - 1:
            note = '。'.join(data.values()) if data else '摄像头与现场均未见异常，核实后排除。'
        signed = _post(actor, path, accepted, 'advance', note=note, **extra)
        if automatic:
            assert signed['automation']['state'] == 'queued'
            assert process_app(ws, release['id'])
            signed = _ok(client.get(path))
        assert len(signed['history']) == i + 1, (code, i, signed.get('automation'))
    final = _ok(client.get(path))
    assert final['status'] == 'completed'
    for i, (done, step) in enumerate(zip(final['history'], flow['steps'], strict=True)):
        assert done['step_id'] == step['id'] and done['completed_at'] and done['note'].strip()
        if step['agent'] == '人工确认':
            assert done['accepted_at'] and done['role'] == step['role']
            assert done['username'] == release['roles'][step['role']]['username']
        else:
            assert done['agent'] == step['agent'] and done['method']
        if code != 'smoke':
            assert done['answers'] == expected[i], (code, i)
    assert final['object_record']['valid']
    assert final['object_record']['current']['note'] == final['history'][-1]['note']
    if parent_id:
        assert final['parent']['id'] == parent_id and final['parent']['subject'] == subject
        parent = _ok(client.get(tasks + '/' + parent_id))
        assert any(item['id'] == final['id'] and item['stage'] == '已归档' for item in parent['children'])
    return final


def test_published_forestry_agent_journeys(client, account):
    with TestClient(app) as staff:
        operator_id, _, _ = _operator(staff, account[2])
        release = _publish(client, operator_id)
        assert sum(len(b['steps']) for b in release['businesses']) == 70
        results = {}
        for code in CODES:
            upstream = {'tending': 'storm', 'planting': 'tending'}.get(code)
            subject = '青松林班' if code in ('storm', 'pest', 'tending', 'planting') else '清溪林区'
            results[code] = _complete(client, staff, release, code, subject,
                                      parent_id=results[upstream]['id'] if upstream else None,
                                      object_ref=results['storm']['id'] if code == 'pest' else None)

        engine().dispose()
        with Session(engine()) as db:
            work = db.scalars(select(IndustryWork).filter_by(
                workspace_id=account[2], app_id=release['id'], release_id=release['release_id'])).all()
            assert Counter(w.agent for w in work) == {'数据管理智能体': 17, '多模感知智能体': 12, '业务智能体': 11}
            assert all(w.state == 'complete' and w.finished_at and w.receipt['basis'] for w in work)
            for source, target in [('storm', 'tending'), ('tending', 'planting'), ('storm', 'pest')]:
                receipts = [w.receipt for w in work if w.task_id == results[target]['id']]
                assert receipts and all(
                    r['experience_id'] == results[source]['id'] and r['source_review'] for r in receipts)

        tasks = URL + '/' + release['id'] + '/tasks'
        wildlife = results['wildlife']
        protected = tasks + '/' + wildlife['id']
        photo = protected + '/photos/' + wildlife['history'][2]['attachment_ids'][0]
        assert client.get(photo).status_code == 200
        assert staff.get(photo).status_code == 404
        assert staff.get(protected).status_code == 404
        assert wildlife['id'] not in {r['id'] for r in _ok(staff.get(tasks))['items']}
        assert _ok(staff.get(tasks + '/' + results['patrol']['id']))['subject'] == wildlife['subject']
        objects = URL + '/' + release['id'] + '/objects'
        matches = _ok(staff.post(objects, json={'subject': wildlife['subject']}))['items']
        assert matches and wildlife['id'] not in {m['task'] for m in matches}
        username, password, workspace = account
        with TestClient(app) as relogged:
            login = _ok(relogged.post('/api/login', json=dict(username=username, password=password)))
            relogged.headers.update({'X-CSRF-Token': login['csrf_token'], 'X-Workspace-ID': workspace})
            archived = _ok(relogged.get(tasks, params={'bucket': 'completed'}))['items']
            assert {r['id'] for r in archived} == {r['id'] for r in results.values()}
            for row in results.values():
                restored = _ok(relogged.get(tasks + '/' + row['id']))
                assert restored['history'] == row['history']
                assert restored['status'] == 'completed'
            assert relogged.get(photo).status_code == 200
            storm = _ok(relogged.get(tasks + '/' + results['storm']['id']))
            linked = storm['object_record']['related']
            assert {card['task'] for card in linked} == {results[k]['id'] for k in ('pest', 'tending', 'planting')}
            assert all(card['completed'] and card['valid'] for card in linked)


def test_smoke_verification_and_response_share_equipment_after_publication(client, account):
    from datetime import timedelta

    from generic_agents.industry_dispatch import _local
    from tests.test_industry_dispatch import _allocation, _command

    with TestClient(app) as staff:
        operator_id, _, _ = _operator(staff, account[2])
        release = _publish(client, operator_id)
        _complete(client, staff, release, 'equipment', '一号机具')
        tasks = URL + '/' + release['id'] + '/tasks'

        def opened(code):
            flow = next(b for b in release['businesses'] if b['sheet']['code'] == code)
            item = _ok(client.post(tasks, json=_create(flow['key'], title=flow['name'],
                subject='东岭', description=flow['trigger'], release_id=release['release_id'])))
            return tasks + '/' + item['id']

        def accept(path):
            item = _ok(client.get(path))
            actor = client if item['can_handle'] else staff
            _post(actor, path, item, 'accept')
            return actor, _ok(actor.get(path))

        smoke = opened('smoke')
        duty, received = accept(smoke)
        assert not _ok(duty.get(smoke + '/dispatch'))['can_request']
        _post(duty, smoke, received, 'advance', note='已收到东岭烟点报告')
        officer, assigned = accept(smoke)
        assert assigned['coordination']['stage'] == 'dispatch'
        route = smoke + '/dispatch'
        start = _local() + timedelta(days=2)
        period = dict(start_at=start.isoformat(timespec='minutes'),
                      end_at=(start + timedelta(hours=2)).isoformat(timespec='minutes'))
        number = PRODUCTION['equipment']['equipment_id']
        booking = _allocation(officer, route, period, number, 'reserve')
        assert _ok(officer.post(route, json=booking))['saved']
        response = opened('response')
        assert process_app(account[2], release['id'])
        coordinator, _ = accept(response)
        check = response + '/dispatch/check'
        window = dict(start=period['start_at'], end=period['end_at'], crew='应急四班')
        busy, = _ok(coordinator.post(check, json=window))['choices']
        assert busy['equipment_id'] == number and busy['blocked']
        record, = _ok(officer.get(route))['records']
        assert _ok(officer.post(route, json=_command(record, 'release')))['saved']
        available, = _ok(coordinator.post(check, json=window))['choices']
        assert available['equipment_id'] == number and not available['blocked']

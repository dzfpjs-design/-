"""Original DOCX to unconfirmed flows, using only disposable content and storage."""
from io import BytesIO
from xml.sax.saxutils import escape
from zipfile import ZipFile

import pytest

from generic_agents.worker import process_once


def upload(client, paragraphs, *, partial=False):
    data = BytesIO()
    xml = ''.join(f'<w:p><w:r><w:t>{escape(line)}</w:t></w:r></w:p>' for line in paragraphs)
    if partial:
        # An embedded object outside of the paragraphs needs manual review.
        xml += '<w:p><w:object/></w:p>'
    with ZipFile(data, 'w') as archive:
        archive.writestr('word/document.xml',
                         '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                         f'<w:body>{xml}</w:body></w:document>')
    reply = client.post('/api/setup/materials', files={'file': ('设计文件.docx', data.getvalue())})
    assert reply.status_code == 201
    row = reply.json()
    assert process_once(row['job_id'])
    item = client.get('/api/setup/materials/' + row['id']).json()
    assert item['status'] == ('needs_input' if partial else 'parsed')
    return item, {key: item[key] for key in ('id', 'version', 'hash', 'engine')}


URL = '/api/setup/candidates/from-material'


def test_one_original_docx_scopes_architecture_and_business_without_confirming(client):
    row, pin = upload(client, [
        '1.1 编制依据', '①文档上传与解析', '上传报告后解析软件架构和业务场景。',
        '8.4.1 系统架构', '系统由业务、感知和数据管理三个智能体共同组成。',
        '（1）观测层', '接收现场设备回传的数据。',
        '8.4.2 业务场景设计', '（1）专业场景配置',
        '①河道管理', '配置日常巡查和汛期预警两项功能。',
        '日常巡查按照巡查计划记录巡查情况，形成河道巡查台账。',
        '汛期预警利用传感器数据核对水位。达到告警条件时，通知值班人员，组织现场核查。',
        '②设施维修', '收到维修申请后，指派维修人员。完成后将检测记录归档。',
        '③报告解析', '解析初步设计并生成业务流程草案。',
        '8.5 投资估算', '①清单统计', '根据采购计划统计硬件数量。'
    ])
    before = client.get('/api/setup/draft').json()
    reply = client.post(URL, json=pin)
    assert reply.status_code == 200, reply.text
    result = reply.json()
    assert [x['title'] for x in result['architecture']] == ['系统架构', '观测层']
    assert [g['name'] for g in result['groups']] == ['河道管理', '设施维修']
    bundle = result['bundle']
    assert bundle['origin'] == 'local_summary'
    assert bundle['material']['id'] == row['id']
    items = bundle['candidates']
    assert [i['name'] for i in items] == ['日常巡查', '汛期预警', '设施维修']
    assert result['groups'][0]['keys'] == [i['key'] for i in items[:2]]
    assert all(i['inference_reason'] and i['steps'] for i in items)
    assert '形成河道巡查台账' in items[0]['steps'][0]['purpose']
    assert '达到告警条件时' in items[1]['steps'][1]['purpose']
    assert '巡查台账' not in str(items[1]['steps'])
    assert '水位' not in str(items[0]['steps'])
    assert client.get('/api/setup/draft').json() == before
    verified = client.post('/api/setup/candidates/preview', json=bundle).json()
    paragraphs = {b['id']: b['text'] for b in row['blocks']}
    for entry in verified['candidates']:
        for part in [entry, *entry['steps']]:
            assert not part['unresolved_sources']
            assert part['citations'] or part['inference_reason']
            for ref in part['citations']:
                assert ref['material_id'] == row['id']
                assert ref['quote'] in paragraphs[ref['block_id']]
    saved = client.post('/api/setup/candidates', json={'revision': before['revision'], 'bundle': bundle})
    assert saved.status_code == 200, saved.text
    assert saved.json()['configuration']['flows'] == {}
    assert client.get('/api/setup/draft').json()['configuration']['businessCandidates'] == bundle


@pytest.mark.parametrize('lines', [
    ['软件架构', '采用分层结构。', '业务场景', '①解析可研报告', '提取文档中的应用场景。'],
    ['应用场景', '①值班核查', '收到申请后核对现场记录。', '②第二项核查', '收到申请后核对现场记录。'],
    ['1.1 投资估算', '①采购设备', '提取汇总数量。'],
])
def test_no_guess_if_unsupported_or_source_ambiguous(client, lines):
    _, pin = upload(client, lines)
    result = client.post(URL, json=pin)
    assert result.status_code == 200
    assert result.json()['bundle'] is None
    assert result.json()['warnings']


def test_reject_changed_or_inaccessible_source_before_scope_scan(client):
    _, pin = upload(client, ['业务场景', '①异常核查', '收到异常线索后安排人员核查。'])
    assert client.post(URL, json={**pin, 'version': pin['version'] + 1}).status_code == 409
    assert client.post(URL, json={**pin, 'hash': '0' * 64}).status_code == 409
    assert client.post(URL, json={**pin, 'id': '0' * 32}).status_code == 404
    assert client.post(URL, json={**pin, 'blocks': []}).status_code == 422
    assert client.post(URL, json=pin).json()['bundle']['candidates'][0]['name'] == '异常核查'


def test_action_conditions_and_parallelism_are_quoted_not_automatically_authorized(client):
    body = ('水质复核利用水面影像及异常线索，结合采样记录核查污染信息。'
            '达到告警条件时，立即通知值班人员，同步组织复核；'
            '在通信和天气条件允许时，安排设备或人员复核，补充现场影像和调查情况。')
    row, pin = upload(client, ['第一章 组织管理架构', '机构设置按职责确定。',
                               '第二章 业务场景设计', '①水质复核', body])
    out = client.post(URL, json=pin).json()
    assert out['architecture'] == []
    item = out['bundle']['candidates'][0]
    assert item['trigger'] == '收到水面影像及异常线索时'
    assert item['output'] == '现场影像和调查情况'
    assert item['sources'][0]['source_text'] == body
    scan, alert, follow_up = item['steps']
    assert scan['agent'] == '多模感知智能体'
    assert alert['name'] == '达到告警条件时，立即通知值班人员，同步组织复核'
    assert follow_up['name'] == '在通信和天气条件允许时，安排设备或人员复核'
    assert all(s['agent'] == '人工确认' and s['role'] and '授权' in s['inference_reason']
               and 'execution' not in s and s['name'] in s['sources'][0]['quote']
               for s in (alert, follow_up))
    assert not item.get('confirmedAt')
    assert not item.get('confirmedSignature')


def test_heading_order_is_not_used_to_guess_function_sources(client):
    _, pin = upload(client, [
        '## 应用场景', '### 设施管理', '包含保养和维修两项功能。',
        '维修接到报修后安排技术人员。', '保养依照维护计划登记。',
        '### 运行管理', '包含巡查和预警两项功能。', '按照巡查计划核对现场情况。'
    ])
    out = client.post(URL, json=pin).json()
    care, repair, shared = out['bundle']['candidates']
    assert care['name'] == '保养' and '接到报修' not in str(care)
    assert repair['name'] == '维修' and '维护计划' not in str(repair)
    assert shared['name'] == '运行管理'
    assert len(out['groups'][1]['keys']) == 1


def test_grouped_docx_review_survives_reload_without_reviewing_missing_input(client, account):
    """Adopt the actual preview; keep grouping separate from source/authorization."""
    from types import SimpleNamespace
    from sqlalchemy.orm import Session
    from generic_agents.db import engine
    from generic_agents.instance_compiler import flow_issues, signature_value

    source, pin = upload(client, [
        '2.3 应用场景', '①异常处置', '包含现场核验和办理回访两项功能。',
        '现场核验安排人员核查，记录现场情况。', '办理回访由专人收集意见。',
    ], partial=True)
    detail = client.post(URL, json=pin)
    assert detail.status_code == 200, detail.text
    summary = detail.json()
    assert summary['bundle']['material']['status'] == 'needs_input'
    assert '暂不能直接发布' in summary['warnings'][0]
    reviewed = client.post('/api/setup/candidates/preview', json=summary['bundle']).json()
    revision = client.get('/api/setup/draft').json()['revision']
    stored = client.post('/api/setup/candidates', json={'revision': revision, 'bundle': summary['bundle']}).json()
    config = stored['configuration']
    config['materials'] = [{k: source[k] for k in ('id', 'name', 'version', 'hash')}]
    config['scenarioGroups'] = summary['groups']
    for item in reviewed['candidates']:
        name = item['name']
        config['businesses'].append(name)
        config['flows'][name] = {
            'candidateKey': item['key'], 'trigger': item['trigger'], 'output': item['output'],
            'inferenceReason': item['inference_reason'], 'citations': item['citations'],
            'candidateUnresolvedSources': item['unresolved_sources'], 'confirmedAt': None,
            'confirmedSignature': None, 'steps': [
                {'id': f'step-{n}', 'candidateKey': step['key'], 'name': step['name'],
                 'purpose': step['purpose'], 'role': step['role'], 'agent': step['agent'],
                 'output': step['output'], 'condition': step['condition'], 'nextId': step['next_key'],
                 'elseId': step['else_key'], 'citations': step['citations'],
                 'inferenceReason': step['inference_reason'],
                 'candidateUnresolvedSources': step['unresolved_sources']}
                for n, step in enumerate(item['steps'])]}
    saved = client.put('/api/setup/draft', json={'revision': stored['revision'], 'configuration': config})
    assert saved.status_code == 200, saved.text
    approval = client.post('/api/setup/candidates/content-review',
                           json={'revision': saved.json()['revision'], 'business': '现场核验', 'action': 'confirm'})
    assert approval.status_code == 200, approval.text
    engine().dispose()
    current = client.get('/api/setup/draft').json()
    assert current == approval.json()['draft']
    config = current['configuration']
    assert config['scenarioGroups'] == summary['groups']
    first, second = (config['flows'][n] for n in ('现场核验', '办理回访'))
    assert [first['candidateKey'], second['candidateKey']] == config['scenarioGroups'][0]['keys']
    assert first['candidateContentReview']['business'] == '现场核验'
    assert 'candidateContentReview' not in second
    assert not first['confirmedAt'] and not first['confirmedSignature']
    assert signature_value(config, first) == signature_value({**config, 'scenarioGroups': []}, first)
    with Session(engine()) as db:
        issues = flow_issues(db, SimpleNamespace(workspace_id=account[2]), config, first,
                             name='现场核验', require_signature=False)
        assert any('引用已失效' in msg for msg in issues)
    config['flows']['现场核验']['steps'][0]['purpose'] = '重新核对依据'
    updated = client.put('/api/setup/draft', json={'revision': current['revision'], 'configuration': config})
    assert updated.status_code == 200, updated.text
    changed = updated.json()['configuration']
    assert 'candidateContentReview' not in changed['flows']['现场核验']
    assert changed['scenarioGroups'] == summary['groups']


def test_named_reviewer_keeps_one_human_decision_even_with_imagery(client):
    _, pin = upload(client, [
        '2 软件架构', '影像比对、地块台账和核查工作台组成应用。',
        '3 业务场景', '3.1 地块用途变化核查', '①用途变化图斑复核',
        '接收图斑变化线索，核对地块编号和登记用途。',
        '比对前后两期遥感影像，标记疑似变化范围。',
        '安排人员现场核查，记录实际用途和现场情况。',
        '负责人复核现场意见，确认是否需要补充调查。'])
    reply = client.post(URL, json=pin)
    assert reply.status_code == 200
    steps = reply.json()['bundle']['candidates'][0]['steps']
    assert len(steps) == 4
    assert steps[1]['agent'] == '多模感知智能体'
    assert steps[2]['role'] == '现场核查人员'
    assert steps[-1]['agent'] == '人工确认' and steps[-1]['role'] == '业务负责人'
    assert steps[-1]['name'] == '确认是否需要补充调查'
    from generic_agents.material_scenarios import _suggest_actor
    assert _suggest_actor('由负责人对卫星影像结果进行复核。') == ('人工确认', '业务负责人')
    assert _suggest_actor('查询台账中的负责人姓名。')[0] == '数据管理智能体'

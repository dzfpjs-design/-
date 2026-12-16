"""A second industry using only its own source and normal configuration APIs."""
from uuid import uuid4

from fastapi.testclient import TestClient

from generic_agents.api import app
from generic_agents.db import engine
from tests.test_industry_preview import URL
from tests.test_industry_tasks import _command, _create, _operator, _post
from tests.test_native_report_reading_pure import doc, p
from tests.test_setup_trial import _adopt_material, _ok


def test_land_short_branch_cannot_avoid_independent_review_after_return(client, account):
    material = doc(''.join(map(p, [
        '2.1 应用场景', '①土地用途核查',
        '收到用途变化线索后，核查人员人工确认地块编号、批准用途、批准范围及期限。',
        '用途不一致或依据不足时，安排人员现场核查，须上传能够辨认位置的现状照片。',
        '复核人审核批文与现场证据，缺件退回原核查人员补充，核实后记录结论并归档。',
    ])))
    saved, item = _adopt_material(client, material, expected_status='parsed')
    assert item['name'] == '土地用途核查'
    config = saved['configuration']
    flow = config['flows'][item['name']]
    check, site, approval = flow['steps']
    assert all(s['agent'] == '人工确认' and s['citations'] for s in flow['steps'])
    check.update(name='核对批准用途', role='用地核查岗', condition='用途不一致或依据不足',
                 nextId=site['id'], elseId=approval['id'])
    site.update(name='核查现场用途', role='用地核查岗', photoRequired=True)
    approval.update(name='复核用途差异', role='用途复核岗', independentReview=True)
    changed = _ok(client.put('/api/setup/draft', json=dict(
        configuration=config, revision=saved['revision'])))
    confirmed = _ok(client.post('/api/setup/candidates/content-review', json=dict(
        revision=changed['revision'], business=item['name'], action='confirm')))['draft']
    with TestClient(app) as reviewer:
        checker = _ok(client.get('/api/me'))['user_id']
        auditor, _, foreign = _operator(reviewer, account[2])
        application = _ok(client.post(URL, json=dict(
            request_id=str(uuid4()), name='用途核查', domain='自然资源管理',
            execution='agents', confirm_manual=True, revision=confirmed['revision'],
            keys=[item['key']], bindings={'用地核查岗': checker, '用途复核岗': auditor})))
        assert 'sheet' not in application['businesses'][0]
        tasks = URL + '/' + application['id'] + '/tasks'
        row = _ok(client.post(tasks, json=_create(item['key'], title='临时用地核查',
                  subject='南区地块', release_id=application['release_id'])))
        path = tasks + '/' + row['id']
        row = _post(client, path, row, 'accept')
        row = _post(client, path, row, 'advance', note='用途一致', condition_met=False)
        assert row['current_step_id'] == approval['id']
        row = _post(reviewer, path, row, 'accept')
        assert row['return_to'] == {'name': check['name'], 'role': check['role']}
        reason = '请补充批准期限'
        row = _post(reviewer, path, row, 'return', note=reason)
        engine().dispose()
        row = _ok(client.get(path))
        assert row['current_step_id'] == check['id'] and row['history'][-1]['note'] == reason
        row = _post(client, path, row, 'accept')
        wrong = _command(row, 'advance', note='改走现场分支', condition_met=True)
        assert client.post(path, json=wrong).status_code == 422
        assert _ok(client.get(path))['version'] == row['version']
        row = _post(client, path, row, 'advance', note='已核对批文期限', condition_met=False)
        row = _post(reviewer, path, row, 'accept')
        result = _post(reviewer, path, row, 'advance', note='复核完成')
        assert result['status'] == 'completed'
        assert [s['step_id'] for s in result['history']] == [check['id'], approval['id']] * 2
        reviewer.headers['X-Workspace-ID'] = foreign
        assert reviewer.get(path).status_code == 404

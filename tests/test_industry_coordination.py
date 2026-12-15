"""A document, a confirmed process, a coordinated trial, and an archive."""
from uuid import uuid4

import pytest

from generic_agents.db import engine
from generic_agents.industry_coordination import _advice
from tests.test_industry_preview import URL, _operational_counts
from tests.test_industry_tasks import _create, _command, _post
from tests.test_setup_trial import _ok, _fixture


@pytest.mark.parametrize('values,label', [
    ({}, '待复核'),
    ({'camera': 'alarm', 'field': 'unknown'}, '待复核'),
    ({'field': 'alarm', 'satellite': 'unknown'}, '待复核'),
    ({'sensor': 'alarm', 'field': 'clear'}, '待复核'),
    ({'sensor': 'clear', 'field': 'clear', 'satellite': 'alarm'}, '待复核'),
    ({'sensor': 'clear', 'field': 'clear', 'satellite': 'unknown'}, '未见异常'),
    ({'camera': 'alarm', 'field': 'alarm'}, '异常')
])
def test_matches_only_explicit_exercise_signals(values, label):
    assert _advice(values)[0] == label


def test_document_through_recovery_field_observation_and_human_decision(client):
    endpoint, revision = _fixture(client, opening='综合视频、传感器等多源线索。达到告警条件时，立即通知值班人员签收。同步安排人员现场核查。')
    owner = _ok(client.get('/api/instances/members'))[0]['id']
    key = endpoint.split('/')[-2]
    body = {'revision': revision, 'request_id': str(uuid4()), 'name': '水位核查', 'domain': '水务',
            'keys': [key], 'confirm_manual': True, 'bindings': {role: owner for role in (
                '值班人员', '业务负责人', '现场核查人员', '观测核对人员', '资料核对人员')}}
    flow = next(iter(_ok(client.get('/api/setup/draft'))['configuration']['flows'].values()))
    assert len(flow['steps']) == 7, [s['name'] for s in flow['steps']]
    app = _ok(client.post(URL, json=body))
    assert len(app['coordination'][key]) == 7
    base = URL + '/' + app['id'] + '/tasks'
    before = _operational_counts()
    first = _ok(client.post(base, json=_create(key, coordinated=True)))
    path = base + '/' + first['id']
    for stage in ('intake', 'dispatch', 'observe', 'field', 'collect', 'assess', 'decide'):
        task = _ok(client.get(path))
        c = task['coordination']
        assert c['stage'] == stage
        current = _post(client, path, task, 'accept')
        assert client.post(path, json=_command(current, 'advance', note='不属于本步',
                                                findings={'field': 'alarm', 'camera': 'clear'})).status_code == 422
        if stage == 'dispatch':
            for action in ('plan', 'start', 'return', 'finish'):
                resp = _ok(client.post(path + '/flight', json=_command(current, action,
                           **({'scenario': 'lost_link'} if action == 'plan' else {}))))
                engine().dispose()
                current = _ok(client.get(path))
                assert current['coordination']['flight'] == resp['flight']
                if action == 'start':
                    assert resp['flight']['status'] == 'lost_link'
                    assert client.post(path, json=_command(current, 'advance', note='交接')).status_code == 409
        if stage in ('observe', 'field'):
            assert client.post(path, json=_command(current, 'advance', note='无分类')).status_code == 422
            vals = {'sensor': 'clear', 'camera': 'alarm'} if stage == 'observe' else {'field': 'alarm'}
            _post(client, path, current, 'save', findings=vals, note='已核对演练数据')
            engine().dispose()
            current = _ok(client.get(path))
            assert current['findings'] == vals
            if stage == 'observe':
                assert '发现异常' not in current['coordination']['inventory']
        if stage == 'collect':
            assert '现场发现异常' in c['suggestion'] and '未计入观测' in c['suggestion']
        if stage == 'assess':
            assert '待复核' in c['suggestion'] and '不一致' in c['suggestion']
        _post(client, path, current, 'advance', note=c['suggestion'] or '已核对，交由负责人安排复查')
    engine().dispose()
    archived = _ok(client.get(path))
    assert archived['status'] == 'completed' and len(archived['history']) == 7
    assert archived['coordination']['stage'] == 'archived' and '待复核' in archived['coordination']['advice']
    assert not archived.get('findings') and _operational_counts() == before

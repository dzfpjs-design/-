"""Exercise the real data graph and model gateway, replacing only the HTTP peer."""
import json
from types import SimpleNamespace
from uuid import uuid4

from fastapi import HTTPException
import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents.contracts import Manifest, digest
from generic_agents.db import engine
from generic_agents.industry_reasoning import reason, reasoning_models
from generic_agents.models import Capability, CloudCall, Entity, Membership, Workspace
from generic_agents.security import Principal


def task(p, agent='业务智能体'):
    app = dict(id=str(uuid4()), release_id=str(uuid4()), execution='agents',
               businesses=[dict(key='review', sheet={'code': 'smoke'})])
    row = SimpleNamespace(id=str(uuid4()), workspace_id=p.workspace_id, app_id=app['id'],
                          release_id=app['release_id'], business_key='review', current_step_id='assess')
    return app, row, {'id': 'assess', 'agent': agent}


def reports():
    return {
        'records': [{'findings': {'field': 'clear'}, 'note': '内部意见', 'attachment_ids': ['图１']}],
        'answers': {'关键数据': '人员姓名'},
        'observations': [{'source': 'camera', 'verdict': 'alarm', 'summary': '敏感位置'}],
        'experience': [{'date': '2026-10-02', 'note': '已联系现场人员。'}],
        'suggestion': '保留专业人员判断。',
    }


def test_evidence_is_local_and_untrusted_notes_do_not_suppress_conflicts():
    p = SimpleNamespace(workspace_id='first')
    app, row, step = task(p)
    result = reason(None, p, app, row, step, reports())
    assert result['method'] == 'rules' and result['model_status'] == 'not_configured'
    assert all(value in result['note'] for value in ['保留专业人员判断', '不一致', '负责人', '历史办理意见', '2026-10-02'])
    assert '敏感位置' not in result['note']
    assert reason(None, p, app, row, step, {})['missing']
    row.workspace_id = 'different'
    with pytest.raises(HTTPException):
        reason(None, p, app, row, step, reports())


@pytest.fixture
def model(account, monkeypatch):
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'disabled-for-disconnected-test')
    with Session(engine(), expire_on_commit=False) as db:
        user = db.scalar(select(Membership.user_id).where(Membership.workspace_id == account[2]))
        p = Principal(user, account[2], 'admin', '')
        spec = Manifest(kind='foundation_model', namespace='industry', name='deepseek',
            version='1.0.0', owner='operator', description='业务建议', allowed_agent_roles=['business'],
            execution={'provider': 'deepseek', 'model': 'deepseek-v4-pro', 'thinking_mode': 'disabled',
                       'max_tokens': 512, 'secret_ref': 'DEEPSEEK_API_KEY'},
            data_policy={'cloud_allowed': True}).model_dump(mode='json')
        cap = Capability(workspace_id=p.workspace_id, kind='foundation_model', namespace='industry',
            name='deepseek', release_version='1.0.0', status='published', content_hash=digest(spec),
            validated_hash=digest(spec), data=spec)
        db.add(cap)
        db.commit()
        yield db, p, cap


def test_real_data_agent_reports_missing_fields_without_raw_data(model):
    db, p, _ = model
    app, row, step = task(p, '数据管理智能体')
    package = Capability(workspace_id=p.workspace_id, kind='domain_package', namespace='forest',
        name='inventory', release_version='1.0.0', status='published', content_hash=digest({}),
        validated_hash=digest({}), data={})
    db.add(package)
    db.flush()
    entity = Entity(workspace_id=p.workspace_id, namespace='forest', entity_type='plot',
                    external_id='hidden', schema_capability_id=package.id, data={'local': '未脱敏的档案'})
    db.add(entity)
    db.flush()
    context = {**reports(), 'entity_ids': [entity.id], 'fields': ['local', 'absent']}
    result = reason(db, p, app, row, step, context)
    assert result['method'] == 'data_agent'
    assert result['evidence_counts'] == {'entities': 1, 'gaps': 1, 'conflicts': 0}
    assert '未脱敏的档案' not in str(result)
    assert '资料缺口 1 处' in result['note']
    assert '冲突 0 处' not in result['note']


def test_guarded_paid_advice_survives_outer_rollback_and_is_not_replayed(model, monkeypatch):
    db, p, cap = model
    app, row, step = task(p)
    assert reasoning_models(db, p) == [{'id': cap.id, 'name': 'deepseek-v4-pro · 1.0.0'}]
    app['reasoning_model_id'] = cap.id
    wires = []

    def http_post(self, url, **options):
        wires.append(str(options['json']))
        reply = {'choices': [{'message': {'content': json.dumps({'checks': ['compare', 'history']})}}],
                 'usage': {'total_tokens': 124}}
        return httpx.Response(200, json=reply, request=httpx.Request('POST', url))

    monkeypatch.setattr(httpx.Client, 'post', http_post)
    pending = Workspace(name='不得由业务建议提交')
    db.add(pending)
    db.flush()
    result = reason(db, p, app, row, step, reports())
    assert result['method'] == 'deepseek' and result['model_status'] == 'succeeded', result
    assert '历史处置结果' in result['note'] and '保留专业人员判断。' in result['note']
    assert len(wires) == 1 and 'conflict' in wires[0]
    for key in [p.workspace_id, p.user_id, app['id'], row.id, '内部意见', '敏感位置',
                '专业人员', '关键数据', '人员姓名', '已联系现场人员', '图１']:
        assert key not in wires[0]
    db.rollback()
    assert db.get(Workspace, pending.id) is None
    with Session(engine()) as again:
        replay = reason(again, p, app, row, step, reports())
        assert replay['model_status'] == 'reused' and replay['note'] == result['note']
        call = again.get(CloudCall, result['call_id'])
        assert call.status == 'succeeded' and call.charged_tokens == 124
        changed = reason(again, p, app, row, step, {**reports(), 'observations': []})
        assert changed['model_status'] == 'uncertain'
        assert len(wires) == 1
    cap.status = 'disabled'
    db.commit()
    assert reasoning_models(db, p) == []
    blocked = reason(db, p, app, row, step, reports())
    assert blocked['method'] == 'rules' and blocked['model_status'] == 'unavailable'
    assert len(wires) == 1


def test_unconfirmed_or_invalid_response_never_dispatches_twice(model, monkeypatch):
    db, p, cap = model
    app, row, step = task(p)
    app['reasoning_model_id'] = cap.id
    sends = []

    def reject(self, url, **options):
        sends.append(1)
        if len(sends) == 1:
            raise httpx.ReadTimeout('no receipt')
        return httpx.Response(200, json={'choices': [{'message': {'content': '{"checks":["fly"]}'}}],
                              'usage': {'total_tokens': 15}}, request=httpx.Request('POST', url))

    monkeypatch.setattr(httpx.Client, 'post', reject)
    for _ in range(2):
        row.id = str(uuid4())
        for attempt in range(2):
            result = reason(db, p, app, row, step, reports())
            assert result['method'] == 'rules' and result['model_status'] == 'uncertain'
            assert 'fly' not in result['note']
            db.rollback()
    assert len(sends) == 2
    failed = db.get(CloudCall, result['call_id'])
    assert failed.status == 'failed' and failed.charged_tokens == 15


def test_prior_clear_result_is_not_a_new_decision_on_conflicting_observation():
    p = SimpleNamespace(workspace_id='forest')
    app, row, step = task(p)
    context = {**reports(), 'suggestion': '建议 · 未见异常。'}
    result = reason(None, p, app, row, step, context)
    assert result['note'].startswith('待复核')
    assert '原核查记录' in result['note']


def test_concurrent_reentry_during_call_cannot_create_second_dispatch(model, monkeypatch):
    db, p, cap = model
    app, row, step = task(p)
    app['reasoning_model_id'] = cap.id
    sends = []

    def observe(self, url, **options):
        sends.append(1)
        assert len(sends) == 1
        with Session(engine()) as concurrent:
            outcome = reason(concurrent, p, app, row, step, reports())
            assert outcome['model_status'] == 'uncertain'
        return httpx.Response(200, json={'choices': [{'message': {'content': '{"checks":["compare"]}'}}],
                              'usage': {'total_tokens': 15}}, request=httpx.Request('POST', url))

    monkeypatch.setattr(httpx.Client, 'post', observe)
    assert reason(db, p, app, row, step, {})['missing']
    assert not sends
    result = reason(db, p, app, row, step, reports())
    assert result['model_status'] == 'succeeded'
    assert len(sends) == 1

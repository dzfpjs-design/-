"""Evidence-backed steps in a released industry workflow.

The industry workflow already fixes the approved steps and authority boundaries.
Only the order of suggested follow-up checks is model-selectable. An advisor
cannot add steps, execute tools, replace a local conclusion or mark work done.
"""
from __future__ import annotations

from datetime import date
import json
import os
import re

from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from . import gateway
from .cloud_provider_policy import provider_enabled
from .config import settings
from .contracts import digest
from .db import engine
from .industry_coordination import _advice
from .models import Capability, CloudCall, Membership, User
from .services import published

_SOURCES = {'camera': '摄像头', 'satellite': '遥感影像', 'sensor': '环境传感器',
            'field': '现场', 'other': '其他观测'}
_RESULTS = {'alarm': '发现异常', 'clear': '未见异常', 'unknown': '无法核实'}
_CHECKS = {
    'compare': '按地点和时间逐项比对不一致的记录。',
    'supplement': '优先补齐缺少的观测和现场反馈。',
    'escalate': '优先提请值班负责人复核异常，跟踪处置进展。',
    'verify': '对照原始记录复核关键依据和适用范围。',
    'follow': '明确责任人和下次检查时间，跟踪变化。',
    'history': '对照历史处置结果，核查同类问题是否再次出现。',
}
_DISPATCH = 'industry-advice-v1'


def _ready():
    return provider_enabled('deepseek') and bool(os.getenv('DEEPSEEK_API_KEY') or settings().deepseek_api_key)


def _eligible(cap):
    data = cap.data
    execution = data.get('execution') or {}
    return (cap.status == 'published' and cap.kind == 'foundation_model'
            and isinstance(execution, dict) and execution.get('provider') == 'deepseek'
            and isinstance(execution.get('model'), str)
            and execution.get('secret_ref') == 'DEEPSEEK_API_KEY'
            and execution.get('task') != 'embedding'
            and 'report_evidence_output' not in execution
            and 'business' in data.get('allowed_agent_roles', [])
            and data.get('data_policy', {}).get('cloud_allowed') is True
            and cap.content_hash == cap.validated_hash == digest(data))


def reasoning_models(db, p):
    """Admin choices, scoped to the exact published release, never its credentials."""
    if p.role != 'admin' or not _ready():
        return []
    query = select(Capability).where(Capability.workspace_id == p.workspace_id,
        Capability.kind == 'foundation_model', Capability.status == 'published').order_by(
            Capability.name, Capability.release_version, Capability.id)
    choices = []
    for cap in db.scalars(query):
        if not _eligible(cap):
            continue
        model = cap.data['execution'].get('model', '')
        label = model if re.fullmatch(r'deepseek[-a-z0-9.]{1,56}', model, re.I) else 'DeepSeek'
        choices.append({'id': cap.id, 'name': label + ' · ' + cap.release_version})
    return choices


def _linked_entities(db, p, context):
    """Query only explicit bindings. Never derive a resource ID from task text."""
    ids = list(dict.fromkeys(context.get('entity_ids') or []))
    if not ids:
        return None
    from .agents import data_agent
    result = data_agent(db, p, {
        'mode': 'structured', 'question': '核对任务关联对象的资料、有效期与观测冲突',
        'entity_ids': ids, 'fields': list(context.get('fields') or []),
    }, learning=False, emit_gaps=False, include_trusted_cases=False)['result']
    return {'entities': len(result['evidence']), 'gaps': len(result['gaps']),
            'conflicts': len(result['conflicts'])}


def _summary(context):
    # A repeated reading is not independent corroboration. Never collapse
    # inconsistent readings into a single 'clear' result.
    votes = {}
    photos = set()
    def accept(source, verdict):
        if source in _SOURCES and verdict in _RESULTS:
            votes.setdefault(source, set()).add(verdict)
    for item in context.get('observations') or []:
        if not item.get('context'):
            accept(item.get('source'), item.get('verdict'))
    for item in context.get('records') or []:
        photos.update(item.get('attachment_ids') or [])
        for source, verdict in (item.get('findings') or {}).items():
            accept(source, verdict)
    values = {}
    for source, group in votes.items():
        definite = group - {'unknown'}
        values[source] = next(iter(definite)) if len(definite) == 1 else 'unknown'
    distinct = set().union(*votes.values()) - {'unknown'}
    return values, {
        'sources': len(votes), 'attachments': len(photos),
        'alarm': 'alarm' in distinct, 'conflict': len(distinct) > 1,
        'incomplete': any(v == 'unknown' for v in values.values()),
        'field': values.get('field', 'unknown'),
        'record_count': len(context.get('records') or []),
        'field_count': len(context.get('answers') or {}),
        'history': bool(context.get('experience')),
    }


def _checks(stats):
    choices = ['verify', 'follow']
    if stats['conflict']:
        choices.insert(0, 'compare')
    if stats['incomplete']:
        choices.insert(0, 'supplement')
    if stats['alarm']:
        choices.insert(0, 'escalate')
    if stats['history']:
        choices.append('history')
    return choices


def _model_request(stats):
    # This projection is the *entire* outbound business payload. No report
    # excerpts, user input, location, images, raw values, IDs or history text.
    choices = _checks(stats)
    schema = {'type': 'object', 'additionalProperties': False, 'required': ['checks'],
              'properties': {'checks': {'type': 'array', 'uniqueItems': True, 'minItems': 1,
                                        'maxItems': 2, 'items': {'enum': choices}}}}
    message = {'instruction': '仅根据汇总指标，从备选核对事项中选择一至两项，按优先顺序返回 JSON。'
                              '异常优先提交负责人，冲突须先核对。不得直接指挥设备或人员。',
               'statistics': stats, 'options': {key: _CHECKS[key] for key in choices}}
    return [{'role': 'user', 'content': json.dumps(message, ensure_ascii=False, sort_keys=True)}], schema


def _authorize(db, p, model_id):
    if not _ready() or p.role not in ('admin', 'operator'):
        return None
    cap = db.scalar(select(Capability).where(Capability.id == model_id, Capability.workspace_id == p.workspace_id)
                    .execution_options(populate_existing=True).with_for_update(read=True))
    if cap is None or not _eligible(cap):
        return None
    role = db.scalar(select(Membership.role).join(User, User.id == Membership.user_id).where(
        User.active.is_(True), Membership.workspace_id == p.workspace_id, User.id == p.user_id)
        .with_for_update(read=True))
    if role != p.role:
        raise HTTPException(403, '工作区权限已变化，请重新登录。')
    return published(db, p, model_id, 'foundation_model')


def _invoke_once(db, p, app, row, step, stats):
    """The gateway binds the fingerprint durably *before* first transport.

    The outer task may roll back. The existing gateway ledger must survive it.
    A prior reserved, failed or unresolved call never permits automatic resend.
    """
    model_id = app.get('reasoning_model_id')
    if not model_id:
        return [], {'model_status': 'not_configured'}
    cap = _authorize(db, p, model_id)
    if cap is None:
        return [], {'model_status': 'unavailable'}
    messages, schema = _model_request(stats)
    slot = digest([_DISPATCH, p.workspace_id, row.app_id, row.release_id, row.id, step['id']])
    version = digest([messages, schema, cap.id, cap.content_hash])
    identity = dict(task_id=_DISPATCH, suggestion_id=slot, job_id=slot, request_hash=version)
    prior = select(CloudCall).where(CloudCall.workspace_id == p.workspace_id,
        CloudCall.data['gateway_dispatch']['identity']['suggestion_id'].astext == slot,
        CloudCall.data['gateway_dispatch']['identity']['task_id'].astext == _DISPATCH)
    uncertain = {'model_status': 'uncertain'}
    # This ledger session never commits the caller's workflow transaction.
    with Session(engine()) as ledger:
        if not ledger.scalar(text('SELECT pg_try_advisory_xact_lock(:key)'), {'key': int(slot[:15], 16)}):
            return [], uncertain
        call = ledger.scalar(prior)
        if call:
            saved = call.data.get('industry_advice', {})
            if (call.status == 'succeeded' and call.capability_id == cap.id
                    and call.data['gateway_dispatch']['identity']['request_hash'] == version
                    and saved.get('version') == version):
                try:
                    gateway.validate(schema, saved.get('answer'))
                except HTTPException:
                    return [], uncertain
                return saved['answer']['checks'], {'model_status': 'reused', 'call_id': call.id}
            return [], {**uncertain, 'call_id': call.id}
        def check_reservation(call_id):
            bound = ledger.scalar(prior.where(CloudCall.id == call_id))
            if (not bound or bound.capability_id != cap.id or bound.status != 'reserved'
                    or bound.data['gateway_dispatch']['identity']['request_hash'] != version):
                raise gateway.ModelBlocked('本次建议的调用记录不匹配。')

        try:
            result, receipt = gateway.cloud_json(cap, messages, schema, p, dispatch_identity=identity,
                                                 on_reserved=check_reservation)
            gateway.validate(schema, result)
        except (gateway.ModelBlocked, HTTPException, KeyError, ValueError, IndexError, TypeError):
            call = ledger.scalar(prior)
            return [], {**uncertain, 'call_id': call.id} if call else {'model_status': 'unavailable'}
        call = ledger.scalar(prior.execution_options(populate_existing=True).with_for_update())
        if (not call or call.id != receipt.get('call_id') or call.status != 'succeeded'
                or call.capability_id != cap.id or call.data['gateway_dispatch']['identity']['request_hash'] != version):
            return [], uncertain
        call.data = {**call.data, 'industry_advice': {'version': version, 'answer': result}}
        recorded = {'model_status': 'succeeded', 'call_id': call.id}
        ledger.commit()
        return result['checks'], recorded


def reason(db, p, app, row, step, context):
    """Run one authorized step. The surrounding workflow owns task persistence."""
    if (row.workspace_id != p.workspace_id or row.app_id != app['id'] or row.release_id != app['release_id']
            or row.current_step_id != step['id'] or app.get('execution') != 'agents'):
        raise HTTPException(409, '任务与当前业务步骤不一致，请刷新。')
    agent = step['agent']
    if agent not in ('数据管理智能体', '业务智能体', '多模感知智能体'):
        raise HTTPException(409, '此步骤需人工确认。')
    values, stats = _summary(context)
    business = next(b for b in app['businesses'] if b['key'] == row.business_key)
    smoke = (business.get('sheet') or {}).get('code') == 'smoke'
    suggestion = (context.get('suggestion') or '').strip()
    result = {'method': 'evidence', 'missing': []}
    parts = [suggestion] if suggestion else []
    if smoke and stats['conflict']:
        # A new observation can contradict the earlier signed collection.
        # Do not repeat its stale 'clear' conclusion as the current decision.
        parts = ['待复核，各路反馈不一致。请核对采集时段、位置和覆盖范围。']
        if suggestion:
            parts.append('原核查记录　' + suggestion)
    elif stats['conflict']:
        parts.append('观测结果不一致，请核对采集时段、位置和覆盖范围。')
    if smoke and (stats['field'] == 'unknown' or not (set(values) - {'field'})):
        stats['incomplete'] = True
    if agent == '数据管理智能体':
        linked = _linked_entities(db, p, context)
        if linked:
            result['method'] = 'data_agent'
            result['evidence_counts'] = linked
            summary = [f"关联对象 {linked['entities']} 个"]
            if linked['gaps']:
                summary.append(f"资料缺口 {linked['gaps']} 处")
            if linked['conflicts']:
                summary.append(f"档案内冲突 {linked['conflicts']} 处")
            parts.append('，'.join(summary) + '。')
        if not suggestion or not smoke:
            parts.append(f"已归集 {stats['record_count']} 份记录、{stats['field_count']} 项数据、"
                         f"{stats['sources']} 类观测、{stats['attachments']} 份附件。")
    if agent == '业务智能体':
        if smoke:
            status, detail = _advice({k: v for k, v in values.items() if k != 'other'})
            if stats['conflict']:
                status, detail = '待复核', '各路反馈不一致。请核对采集时段、位置和覆盖范围。'
            result['assessment'] = {'status': status, 'reason': detail}
        if not (suggestion or values or stats['record_count'] or stats['field_count'] or stats['attachments']):
            return {**result, 'note': '请补充办理依据。', 'missing': ['补充相关资料或观测结果']}
        if not suggestion and smoke:
            status, detail = _advice({k: v for k, v in values.items() if k != 'other'})
            if not stats['conflict']:
                parts.append(f'{status}。{detail}')
        choices, receipt = _invoke_once(db, p, app, row, step, stats)
        result.update(receipt, method='deepseek' if choices else 'rules')
        if not choices and (not suggestion or stats['alarm'] or stats['conflict']):
            choices = _checks(stats)[:1]
        if stats['alarm'] and 'escalate' not in choices:
            choices.insert(0, 'escalate')
        parts.extend(_CHECKS[key] for key in choices)
        experience = context.get('experience') or []
        if experience:
            first = experience[0]
            previous = ' '.join((first.get('note') or '').split())[:150]
            try:
                when = date.fromisoformat(first.get('date', '')).isoformat()
            except (ValueError, TypeError):
                when = ''
            if previous:
                parts.append(f'历史办理意见（{when}）　{previous}' if when else f'历史办理意见　{previous}')
    if not suggestion and values:
        readings = [f'{_SOURCES[k]}{_RESULTS[v]}' for k, v in values.items()]
        parts.insert(0, '，'.join(readings) + '。')
    if not suggestion and not (values or stats['record_count'] or stats['field_count']
                               or stats['attachments'] or result.get('evidence_counts')):
        result['missing'].append('补充相关资料或观测结果')
    result['note'] = '\n'.join(dict.fromkeys(parts)) or '请补充相关资料或观测结果。'
    return result

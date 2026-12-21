"""Immutable application releases, human responsibilities and agent execution plans."""
from collections import defaultdict
from datetime import timezone
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Response
from pydantic import Field, StrictBool, StringConstraints
from sqlalchemy import select
from uuid import UUID

from .contracts import Contract, digest
from .evidence import evidence_bytes
from .models import DomainInstance, InstanceRelease, Membership, SetupMaterial, User
from .services import require, scoped
from .setup_api import DB, P
from .setup_content_review import FIELD, _lock_actor
from .setup_trial import _edges, _scope, _verify_reading

router = APIRouter(prefix='/api/industry-apps')
_SCHEMA = 'manual-industry-trial-v1'
_ACTIVE = 'industry_active'
_AGENT_SCHEMA = 'industry-agents-v1'
_GENERATED = 'industry.trial.generated'
_MISSING = '找不到有权查看的业务应用。'
_INVALID = '应用版本或来源已变化，请重新核对。'
_CONFLICT = '生成请求已使用，请核对原请求。'
_ROLES = {'多模感知智能体': '观测核对人员', '数据管理智能体': '资料核对人员', '业务智能体': '业务负责人'}
Key = Annotated[str, StringConstraints(pattern=r'^[a-z][a-z0-9_]{0,39}$')]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80, pattern=r'^[^\x00]+$')]


class GeneratePreview(Contract):
    revision: int = Field(strict=True, ge=1, le=2147483647)
    request_id: UUID
    name: Label
    domain: Label
    keys: list[Key] = Field(min_length=1, max_length=20)
    bindings: dict[Annotated[str, StringConstraints(min_length=1, max_length=100)], str] = Field(max_length=320)
    confirm_manual: StrictBool
    execution: Literal['manual', 'agents'] = 'manual'
    target_id: UUID | None = None
    base_release_id: UUID | None = None


def _need(condition, detail=_INVALID, status=409):
    if not condition:
        raise HTTPException(status, detail)


def _member_names(db, p, ids, *, lock, worker=False):
    query = (select(User.id, User.username, Membership.role)
             .join(Membership, Membership.user_id == User.id)
             .where(Membership.workspace_id == p.workspace_id, User.active.is_(True),
                    Membership.role.in_(['admin', 'operator']), User.id.in_(ids | {p.user_id}))
             .order_by(User.id))
    if lock:
        _lock_actor(db, p)
    if lock or worker:
        query = query.with_for_update(read=True)
    rows = {identity: (name, role) for identity, name, role in db.execute(query)}
    _need(p.user_id in rows and rows[p.user_id][1] == p.role, '工作区权限已变化，请重新登录。', 403)
    _need(ids <= rows.keys(), '有岗位的账号已停用或不属于此工作区，请重新选择。')
    return {identity: values[0] for identity, values in rows.items()}


def _bind(db, p, businesses, bindings):
    roles = {step['role'] for business in businesses for step in business['steps'] if 'support_role' not in step}
    _need(set(bindings) == roles and all(0 < len(v) <= 36 and '\x00' not in v for v in bindings.values()),
          '请为每个岗位明确选择一个有效账号。', 422)
    names = _member_names(db, p, set(bindings.values()), lock=True)
    return {role: {'user_id': identity, 'username': names[identity]} for role, identity in bindings.items()}


def _assign_agents(rows):
    for i, step in enumerate(rows):
        if step['agent'] == '人工确认':
            continue
        # A missing observation goes to the closest responsible person,
        # never to a fictitious account representing an agent.
        candidates = rows[i+1:] + rows[:i][::-1]
        step['support_role'] = next((s['role'] for s in candidates if s['agent'] == '人工确认'), '')
        step['role'] = step['agent']
    return rows


def _compile_steps(steps, execution):
    _need(steps and all(isinstance(step.get(key, ''), str) for step in steps
                        for key in ('id', 'condition', 'nextId', 'elseId', 'purpose')),
          '请先核对步骤和分支。', 422)
    edges = _edges(steps)
    graph = defaultdict(set)
    for (start, _), end in edges.items():
        if end:
            graph[start].add(end)
    seen = set()

    def visit(node, path):
        _need(node not in path, '请先消除流程中的循环。', 422)
        if node not in seen:
            seen.add(node)
            for child in graph[node]:
                visit(child, path | {node})

    visit(steps[0]['id'], set())
    _need(len(seen) == len(steps), '存在无法到达的步骤，请先核对流程。', 422)
    rows = []
    for step in steps:
        agent = step['agent']
        role = step['role'].strip() if agent == '人工确认' else _ROLES[agent]
        _need(role and role not in {'__proto__', 'constructor', 'prototype'}, '请先核对岗位名称。', 422)
        checks = {}
        for field, key in [('photoRequired', 'photo_required'), ('independentReview', 'independent_review')]:
            value = step.get(field, False)
            _need(type(value) is bool and (not value or agent == '人工确认'),
                  '请在人工办理步骤中设置照片和审核要求。', 422)
            if value:
                checks[key] = True
        rows.append({**checks, 'id': step['id'], 'name': step['name'], 'agent': agent, 'role': role,
                     'purpose': step.get('purpose', ''), 'output': step['output'],
                     'condition': step.get('condition', '').strip(), 'nextId': step.get('nextId') or 'auto',
                     'elseId': step.get('elseId') or 'end', 'citations': step.get('citations', [])})
    return _assign_agents(rows) if execution == 'agents' else rows


def _manual_steps(steps):
    return _compile_steps(steps, 'manual')


def _source(material):
    return {'id': material.id, 'name': material.name, 'hash': material.sha256,
            'evidence_id': material.evidence_id, 'version': material.version,
            'engine': material.data.get('engine'), 'status': material.status,
            'blocks_hash': digest(material.data.get('blocks', []))}


def _check_reviewers(business, roles):
    # The graph has already been validated as acyclic. Follow *all* incoming
    # branches past any automated steps to the nearest human signers.
    steps = business['steps']
    by_id = {s['id']: s for s in steps}
    parents = defaultdict(set)
    for (start, _), end in _edges(steps).items():
        if end:
            parents[end].add(start)
    for review in steps:
        if not review.get('independent_review'):
            continue
        reviewer = roles[review['role']]['user_id']
        message = f"“{review['name']}”需由另一人审核，请先安排前一步办理人并分配不同账号。"
        pending, seen = [review['id']], set()
        while pending:
            key = pending.pop()
            if key in seen:
                continue
            seen.add(key)
            _need(parents[key], message, 422)
            for source in parents[key]:
                prev = by_id[source]
                if prev['agent'] == '人工确认':
                    _need(roles[prev['role']]['user_id'] != reviewer, message, 422)
                else:
                    pending.append(source)


def _snapshot(db, p, body):
    from .forest_catalog import form_binding
    businesses, references = [], []
    first = None
    # _scope takes a lock on this workspace's draft and verifies the current
    # content approval, source version and custody of every selected flow.
    for key in body.keys:
        _, name, flow, material, raw, binding, _ = _scope(db, p, key, body.revision)
        if not first:
            first = material.id
        _need(first == material.id)
        parts = [flow, *flow['steps']]
        _need(any(part.get('citations') for part in parts), '该流程没有可核对的原文，请补充依据。')
        references.extend(parts)
        review = flow[FIELD]
        businesses.append({
            'key': key, 'name': name, 'trigger': flow['trigger'], 'output': flow['output'],
            **form_binding(flow), 'steps': _compile_steps(flow['steps'], body.execution), 'citations': flow.get('citations', []),
            'review': {'actor_id': review['actor_id'], 'confirmed_at': review['confirmedAt'],
                       'content_hash': digest(review['signature']), 'basis_hash': binding}})
    roles = _bind(db, p, businesses, body.bindings)
    for business in businesses:
        _check_reviewers(business, roles)
    # A single read of the accepted-revisions view for the entire selection.
    _verify_reading({'steps': references}, material, raw)
    return {'schema': _AGENT_SCHEMA if body.execution == 'agents' else _SCHEMA, 'workspace_id': p.workspace_id, 'actor_id': p.user_id,
            'name': body.name, 'domain': body.domain, 'roles': roles,
            'businesses': businesses, 'source': _source(material)}


def _validate_source(db, p, pin, *, shared_lock=False):
    material = scoped(db, SetupMaterial, pin['id'], p, not shared_lock, shared_lock=shared_lock)
    # A note or category edit advances SetupMaterial.version without changing
    # the signed source. New publications still require the exact approved
    # draft/material revision in _scope. Never rewrite an existing release.
    _need(not material.archived and material.version >= pin['version']
          and _source(material) == {**pin, 'version': material.version},
          '引用的资料已变化，请重新核对。')
    evidence, _ = evidence_bytes(db, p, material.evidence_id)
    _need(evidence.sha256 == pin['hash'])


def _app(instance, release, p):
    active = instance.status == _ACTIVE
    schema = _AGENT_SCHEMA if active else _SCHEMA
    namespace = 'industry_' if active else 'trial_'
    head = instance.data.get('release_id')
    historical = release.id != head
    history = instance.data.get('history', {})
    pin = history.get(release.id) if historical else instance.data
    _need(instance.status in ('trial', _ACTIVE)
          and instance.active_release_id == (head if active else None)
          and (not historical or active) and isinstance(pin, dict)
          and instance.namespace == namespace + instance.id.replace('-', '')
          and instance.workspace_id == release.workspace_id == p.workspace_id
          and release.status == instance.status and release.instance_id == instance.id
          and release.package_id is None and release.release_number == pin.get('number', 1)
          and instance.data.get('scope') == schema, _MISSING, 404)
    frozen = release.data.get('snapshot')
    _need(isinstance(frozen, dict) and frozen.get('schema') == schema
          and frozen.get('workspace_id') == p.workspace_id and frozen.get('actor_id') == release.actor_id
          and digest(frozen) == release.configuration_hash == pin.get('basis_hash'))
    # Reassign the duty only. Release content and completed signatures stay pinned.
    delegated = instance.data.get('role_transfers', {}).get(release.id, {}) if active else {}
    _need(isinstance(delegated, dict) and delegated.keys() <= frozen['roles'].keys())
    roles = {**frozen['roles'], **delegated}
    _need(p.role == 'admin' or (p.user_id in instance.data['members'] and
          any(r['user_id'] == p.user_id for r in roles.values())),
          _MISSING, 404)
    from .industry_coordination import profile
    modes = {b['key']: plan for b in frozen['businesses'] if (plan := profile(b['steps']))}
    return {'coordination': modes,
            **({'execution': 'agents', 'supervisor_id': release.actor_id,
                'active_release_id': head, 'release_number': release.release_number,
                'has_history': bool(history)} if active else {}),
            'id': instance.id, 'release_id': release.id, 'created_at': instance.created_at.astimezone(timezone.utc).isoformat(),
            'roles': roles,
            **{k: frozen[k] for k in ('name', 'domain', 'businesses', 'source')}}


def _task_roles(app, key, actor):
    # Narrow only human task writes. Include every branch, human reviewer
    # and automated step's support role, not just the signer at this step.
    roles = app['roles']
    if key is None or app.get('execution') != 'agents':
        return roles
    business = next((b for b in app['businesses'] if b['key'] == key), None)
    _need(business and business['steps'], '当前应用中找不到这项业务，请重新选择。')
    required = {step.get('support_role', step['role']) for step in business['steps']}
    if '' in required:  # A fully automatic workflow depends on its supervisor.
        return roles
    _need(required <= roles.keys())
    return {name: person for name, person in roles.items()
            if name in required or person['user_id'] == actor}


def load_app(db, p, identity, *, for_write=False, release_id=None, task_business=None):
    """Historical reads depend on membership. Advancing also checks all relevant pins."""
    require(p, 'admin', 'operator')
    instance = scoped(db, DomainInstance, identity, p, for_write)
    _need(instance.status in ('trial', _ACTIVE) and instance.data.get('release_id'), _MISSING, 404)
    if release_id and release_id != instance.data['release_id']:
        _need(release_id in instance.data.get('history', {}), _MISSING, 404)
    release = scoped(db, InstanceRelease, release_id or instance.data['release_id'], p, for_write)
    app = _app(instance, release, p)
    if for_write:
        _validate_source(db, p, app['source'])
        roles = _task_roles(app, task_business, p.user_id)
        names = _member_names(db, p, {r['user_id'] for r in roles.values()}, lock=True)
        _need(all(names[role['user_id']] == role['username'] for role in roles.values()),
              '岗位账号已变化，请重新核对。')
    else:
        _member_names(db, p, set(), lock=False)
    return app


def load_task_app(db, p, app_id, task_id, *, for_write=False, task_only=False):
    from .industry_task_models import IndustryTask

    require(p, 'admin', 'operator')
    if for_write:
        scoped(db, DomainInstance, app_id, p, True)
    pinned = db.execute(select(IndustryTask.release_id, IndustryTask.business_key).where(
        IndustryTask.workspace_id == p.workspace_id, IndustryTask.app_id == app_id,
        IndustryTask.id == task_id)).one_or_none()
    _need(pinned, '当前应用没有这项任务。', 404)
    return load_app(db, p, app_id, for_write=for_write, release_id=pinned.release_id,
                    task_business=pinned.business_key if task_only else None)


@router.get('')
def list_apps(p: P, db: DB, response: Response):
    require(p, 'admin', 'operator')
    response.headers['Cache-Control'] = 'no-store'
    _member_names(db, p, set(), lock=False)
    query = (select(DomainInstance, InstanceRelease)
             .join(InstanceRelease, InstanceRelease.instance_id == DomainInstance.id)
             .where(DomainInstance.workspace_id == p.workspace_id, DomainInstance.status.in_(['trial', _ACTIVE]),
                    InstanceRelease.workspace_id == p.workspace_id, InstanceRelease.status == DomainInstance.status,
                    InstanceRelease.id == DomainInstance.data['release_id'].as_string())
             .order_by(DomainInstance.created_at.desc(), DomainInstance.id.desc()))
    if p.role != 'admin':
        query = query.where(DomainInstance.data['members'].contains([p.user_id]))
    result = []
    for instance, release in db.execute(query):
        app = _app(instance, release, p)
        result.append({**({'execution': 'agents', 'release_id': release.id,
                            'release_number': release.release_number} if app.get('execution') else {}), 'id': app['id'], 'name': app['name'], 'domain': app['domain'],
                       'created_at': app['created_at'], 'business_count': len(app['businesses'])})
    return result


@router.get('/{identity}')
def read_app(identity: str, p: P, db: DB, response: Response):
    response.headers['Cache-Control'] = 'no-store'
    return load_app(db, p, identity)


@router.post('')
def generate_app(body: GeneratePreview, p: P, db: DB, response: Response):
    require(p, 'admin')
    response.headers['Cache-Control'] = 'no-store'
    _need(body.confirm_manual and len(set(body.keys)) == len(body.keys),
          '请确认业务范围和岗位分工。', 422)
    from .industry_versions import publish
    return publish(db, p, body)

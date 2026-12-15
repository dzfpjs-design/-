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
from .instance_generation import lock_request
from .models import Audit, DomainInstance, InstanceRelease, Membership, SetupMaterial, User, uid
from .services import audit, require, scoped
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
        rows.append({'id': step['id'], 'name': step['name'], 'agent': agent, 'role': role,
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
    # A single read of the accepted-revisions view for the entire selection.
    _verify_reading({'steps': references}, material, raw)
    return {'schema': _AGENT_SCHEMA if body.execution == 'agents' else _SCHEMA, 'workspace_id': p.workspace_id, 'actor_id': p.user_id,
            'name': body.name, 'domain': body.domain, 'roles': roles,
            'businesses': businesses, 'source': _source(material)}


def _validate_source(db, p, pin):
    material = scoped(db, SetupMaterial, pin['id'], p, True)
    _need(not material.archived and _source(material) == pin, '引用的资料已变化，请重新核对。')
    evidence, _ = evidence_bytes(db, p, material.evidence_id)
    _need(evidence.sha256 == pin['hash'])


def _app(instance, release, p):
    active = instance.status == _ACTIVE
    schema = _AGENT_SCHEMA if active else _SCHEMA
    namespace = 'industry_' if active else 'trial_'
    _need(instance.status in ('trial', _ACTIVE)
          and instance.active_release_id == (release.id if active else None)
          and instance.namespace == namespace + instance.id.replace('-', '')
          and instance.workspace_id == release.workspace_id == p.workspace_id
          and release.status == instance.status and release.instance_id == instance.id
          and release.package_id is None and release.release_number == instance.data.get('number', 1)
          and release.id == instance.data.get('release_id')
          and instance.data.get('scope') == schema, _MISSING, 404)
    frozen = release.data.get('snapshot')
    _need(isinstance(frozen, dict) and frozen.get('schema') == schema
          and frozen.get('workspace_id') == p.workspace_id and frozen.get('actor_id') == release.actor_id
          and digest(frozen) == release.configuration_hash == instance.data.get('basis_hash'))
    _need(p.role == 'admin' or any(r['user_id'] == p.user_id for r in frozen['roles'].values()),
          _MISSING, 404)
    from .industry_coordination import profile
    modes = {b['key']: plan for b in frozen['businesses'] if (plan := profile(b['steps']))}
    return {'coordination': modes,
            **({'execution': 'agents', 'supervisor_id': release.actor_id} if active else {}),
            'id': instance.id, 'release_id': release.id, 'created_at': instance.created_at.astimezone(timezone.utc).isoformat(),
            **{k: frozen[k] for k in ('name', 'domain', 'roles', 'businesses', 'source')}}


def load_app(db, p, identity, *, for_write=False):
    """Historical reads depend on membership. Advancing also checks all pins."""
    require(p, 'admin', 'operator')
    instance = scoped(db, DomainInstance, identity, p, for_write)
    _need(instance.status in ('trial', _ACTIVE) and instance.data.get('release_id'), _MISSING, 404)
    release = scoped(db, InstanceRelease, instance.data['release_id'], p, for_write)
    app = _app(instance, release, p)
    if for_write:
        _validate_source(db, p, app['source'])
        names = _member_names(db, p, {r['user_id'] for r in app['roles'].values()}, lock=True)
        _need(all(names[role['user_id']] == role['username'] for role in app['roles'].values()),
              '岗位账号已变化，请重新核对。')
    else:
        _member_names(db, p, set(), lock=False)
    return app


@router.get('')
def list_apps(p: P, db: DB, response: Response):
    require(p, 'admin', 'operator')
    response.headers['Cache-Control'] = 'no-store'
    _member_names(db, p, set(), lock=False)
    query = (select(DomainInstance, InstanceRelease)
             .join(InstanceRelease, InstanceRelease.instance_id == DomainInstance.id)
             .where(DomainInstance.workspace_id == p.workspace_id, DomainInstance.status.in_(['trial', _ACTIVE]),
                    InstanceRelease.workspace_id == p.workspace_id, InstanceRelease.status == DomainInstance.status)
             .order_by(DomainInstance.created_at.desc(), DomainInstance.id.desc()))
    if p.role != 'admin':
        query = query.where(DomainInstance.data['members'].contains([p.user_id]))
    result = []
    for instance, release in db.execute(query):
        app = _app(instance, release, p)
        result.append({**({'execution':'agents'} if app.get('execution') else {}), 'id': app['id'], 'name': app['name'], 'domain': app['domain'],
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
    request_id = str(body.request_id)
    request_hash = digest(body.model_dump(mode='json', exclude_defaults=True))
    lock_request(db, body.request_id)
    receipt = db.scalar(select(Audit).where(Audit.action == _GENERATED,
                                            Audit.data['request_id'].as_string() == request_id))
    if receipt:
        _need(receipt.workspace_id == p.workspace_id and receipt.actor_id == p.user_id
              and receipt.data.get('request_hash') == request_hash, _CONFLICT)
        app = load_app(db, p, receipt.object_id)
        _need(receipt.data['release_id'] == app['release_id'], _CONFLICT)
        return app
    frozen = _snapshot(db, p, body)
    signature = digest(frozen)
    active = body.execution == 'agents'
    status = _ACTIVE if active else 'trial'
    release = db.scalar(select(InstanceRelease).join(DomainInstance, DomainInstance.id == InstanceRelease.instance_id).where(
        DomainInstance.status == status, InstanceRelease.workspace_id == p.workspace_id, InstanceRelease.actor_id == p.user_id,
        InstanceRelease.status == status, InstanceRelease.configuration_hash == signature))
    if release:
        app = load_app(db, p, release.instance_id)
    else:
        identity = uid()
        instance = DomainInstance(id=identity, workspace_id=p.workspace_id,
                                  namespace=('industry_' if active else 'trial_') + identity.replace('-', ''), status=status,
                                  data={'scope': frozen['schema'], 'name': body.name, 'domain': body.domain,
                                        'basis_hash': signature, 'release_id': uid(),
                                        'members': sorted(set(body.bindings.values()))})
        db.add(instance)
        db.flush()
        release = InstanceRelease(id=instance.data['release_id'], workspace_id=p.workspace_id,
                                  instance_id=identity, actor_id=p.user_id, status=status,
                                  package_id=None, release_number=1, configuration_hash=signature,
                                  data={'snapshot': frozen, 'configuration_revision': body.revision,
                                        'available_business_ids': []})
        db.add(release)
        db.flush()
        if active:
            from .industry_automation import authorize
            instance.active_release_id = release.id
            authorize(db, p, instance, release)
        app = _app(instance, release, p)
    audit(db, p, _GENERATED, app['id'], {'request_id': request_id, 'request_hash': request_hash,
                                        'release_id': app['release_id'], 'basis_hash': signature})
    db.commit()
    return app

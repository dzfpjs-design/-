"""Publish one application lineage. Old releases stay pinned to existing tasks."""
from datetime import timezone
from uuid import UUID

from fastapi import APIRouter, Response
from sqlalchemy import func, select

from .contracts import Contract, digest
from .industry_automation import authorize, settings_for
from .industry_preview import (_ACTIVE, _CONFLICT, _GENERATED, _MISSING, _app, _need,
                               load_app)
from .industry_publication import compare, context_summary, record_context
from .industry_task_models import IndustryTask
from .instance_generation import lock_request
from .models import Audit, DomainInstance, InstanceRelease, uid
from .services import audit, require, scoped
from .setup_api import DB, P

router = APIRouter(prefix='/api/industry-apps')
_STALE = '应用版本已经变化，请刷新后再核对。'


class Restore(Contract):
    base_release_id: UUID
    source_release_id: UUID
    request_id: UUID


def _receipt(db, p, request_id, request_hash):
    lock_request(db, request_id)
    receipt = db.scalar(select(Audit).where(
        Audit.action == _GENERATED, Audit.data['request_id'].as_string() == str(request_id)))
    if receipt:
        _need(receipt.workspace_id == p.workspace_id and receipt.actor_id == p.user_id
              and receipt.data.get('request_hash') == request_hash, _CONFLICT)
        return load_app(db, p, receipt.object_id, release_id=receipt.data['release_id'])


def _finish(db, p, request_id, request_hash, instance, release):
    app = _app(instance, release, p)
    audit(db, p, _GENERATED, instance.id, {
        'request_id': str(request_id), 'request_hash': request_hash,
        'release_id': release.id, 'basis_hash': release.configuration_hash})
    db.commit()
    return app


def _existing(db, p, identity, expected):
    instance = scoped(db, DomainInstance, identity, p, True)
    _need(instance.status == _ACTIVE, _MISSING, 404)
    _need(instance.active_release_id == str(expected), _STALE)
    previous = scoped(db, InstanceRelease, instance.active_release_id, p, True)
    return instance, previous, _app(instance, previous, p)


def _pending(p, identity, *, retain_linked=False):
    from .fire_joint_dispatch import independent
    query = select(IndustryTask.release_id, func.count()).where(
        IndustryTask.workspace_id == p.workspace_id, IndustryTask.app_id == identity,
        IndustryTask.status != 'completed').group_by(IndustryTask.release_id)
    return query if retain_linked else query.where(independent())


def _unchanged_assignments(old, new):
    return all(new.get(role) == actor for role, actor in old.items())


def _live_access(db, p, instance, current, frozen):
    """Advance only live settings, never use permissions from the restored snapshot."""
    from .industry_flight import ensure_can_publish
    from .industry_observation import IndustryObservationGrant
    from .industry_sources import IndustrySourceGrant

    ensure_can_publish(db, p, current)
    if db.scalar(_pending(p, instance.id, retain_linked=True).limit(1)):
        _need(_unchanged_assignments(current['roles'], frozen['roles']),
              '还有在办任务，请保留原岗位和人员，或待相关任务办结后调整。')
    same_scope = (current['roles'] == frozen['roles'] and current['domain'] == frozen['domain']
                  and {b['key'] for b in current['businesses']} == {b['key'] for b in frozen['businesses']})
    opt = settings_for(db, current, p.workspace_id)
    _need(same_scope or not opt.reasoning_model_id,
          '业务或人员范围已变，请先在应用中取消研判模型，再发布。')
    groups = []
    for grant in (IndustryObservationGrant, IndustrySourceGrant):
        rows = db.scalars(select(grant).where(
            grant.workspace_id == p.workspace_id, grant.app_id == instance.id,
            grant.release_id == current['release_id']).with_for_update()).all()
        _need(same_scope or not any(row.bound for row in rows),
              '业务或人员范围已变，请先取消原观测授权和资料关联，再发布。')
        groups.append(rows)
    return opt, groups


def _carry_access(opt, groups, new_id):
    for rows in groups:
        for row in rows:
            row.release_id = new_id
            row.version += 1
    # Both old and new tasks must go through this one revocable switch.
    opt.release_id = new_id
    opt.revision += 1


def _content(snapshot):
    return {key: value for key, value in snapshot.items() if key != 'publication'}


def _append(db, p, target, frozen, revision, restored=None):
    instance, prior, current = target
    opt, groups = _live_access(db, p, instance, current, frozen)
    context = record_context(db, p.workspace_id, opt, *groups)
    original = prior.data['snapshot']
    if ({**_content(original), 'roles': current['roles']} == frozen and
            original.get('publication', {}).get('context') == context):
        return instance, prior
    number = prior.release_number + 1
    lineage = dict(previous=prior.id, number=number, restored_from=restored)
    # Including provenance allows a return to identical content as a new immutable release.
    pinned = {**frozen, 'publication': {**lineage, 'context': context}}
    release = InstanceRelease(id=uid(), workspace_id=p.workspace_id, instance_id=instance.id,
        actor_id=p.user_id, status=_ACTIVE, release_number=number, configuration_hash=digest(pinned),
        data={'snapshot': pinned, 'configuration_revision': revision, 'available_business_ids': []})
    db.add(release)
    db.flush()
    _carry_access(opt, groups, release.id)
    history = {**instance.data.get('history', {}),
               prior.id: {'number': prior.release_number, 'basis_hash': prior.configuration_hash}}
    instance.active_release_id = release.id
    instance.version += 1
    instance.data = {**instance.data, 'number': number, 'history': history,
        'name': frozen['name'], 'domain': frozen['domain'], 'content_hash': digest(frozen),
        'release_id': release.id, 'basis_hash': release.configuration_hash,
        'members': sorted({role['user_id'] for role in frozen['roles'].values()})}
    audit(db, p, 'industry.version.restored' if restored else 'industry.version.published',
          instance.id, {**lineage, 'release_id': release.id, 'configuration_revision': revision})
    db.flush()
    return instance, release


def _create(db, p, body, frozen):
    active = body.execution == 'agents'
    status = _ACTIVE if active else 'trial'
    signature = digest(frozen)
    # Preserve idempotence for clients predating explicit updates. Compare
    # current content only. Historic matches never silently switch a release.
    pair = db.execute(select(DomainInstance, InstanceRelease).join(InstanceRelease,
        InstanceRelease.instance_id == DomainInstance.id).where(
        DomainInstance.workspace_id == p.workspace_id, DomainInstance.status == status,
        InstanceRelease.workspace_id == p.workspace_id, InstanceRelease.actor_id == p.user_id,
        InstanceRelease.id == DomainInstance.data['release_id'].as_string(),
        InstanceRelease.status == status, func.coalesce(DomainInstance.data['content_hash'].as_string(),
            InstanceRelease.configuration_hash) == signature).limit(2)).all()
    if pair:
        _need(len(pair) == 1, '有多个相同配置的应用，请从列表选择。')
        instance, release = pair[0]
        _need({**_content(release.data['snapshot']), 'roles': _app(instance, release, p)['roles']} == frozen)
        return instance, release

    pinned = {**frozen, 'publication': {'context': record_context(db, p.workspace_id)}} if active else frozen
    identity = uid()
    instance = DomainInstance(id=identity, workspace_id=p.workspace_id,
        namespace=('industry_' if active else 'trial_') + identity.replace('-', ''), status=status,
        data={'scope': frozen['schema'], 'name': body.name, 'domain': body.domain,
              'basis_hash': digest(pinned), 'content_hash': signature, 'release_id': uid(), 'members': sorted(set(body.bindings.values()))})
    db.add(instance)
    db.flush()
    release = InstanceRelease(id=instance.data['release_id'], workspace_id=p.workspace_id,
        instance_id=identity, actor_id=p.user_id, status=status,
        package_id=None, release_number=1, configuration_hash=digest(pinned),
        data={'snapshot': pinned, 'configuration_revision': body.revision, 'available_business_ids': []})
    db.add(release)
    db.flush()
    if active:
        instance.active_release_id = release.id
        authorize(db, p, instance, release)
    return instance, release


def publish(db, p, body):
    from .industry_preview import _snapshot

    request_hash = digest(body.model_dump(mode='json', exclude_defaults=True))
    saved = _receipt(db, p, body.request_id, request_hash)
    if saved:
        return saved
    _need((body.target_id is None) == (body.base_release_id is None)
          and (not body.target_id or body.execution == 'agents'), '请明确选择要更新的应用和版本。', 422)
    target = _existing(db, p, str(body.target_id), body.base_release_id) if body.target_id else None
    frozen = _snapshot(db, p, body)
    result = _append(db, p, target, frozen, body.revision) if target else _create(db, p, body, frozen)
    return _finish(db, p, body.request_id, request_hash, *result)


@router.get('/receipts/{request_id}')
def receipt(request_id: UUID, p: P, db: DB, response: Response):
    require(p, 'admin')
    response.headers['Cache-Control'] = 'no-store'
    saved = db.scalar(select(Audit).where(
        Audit.workspace_id == p.workspace_id, Audit.actor_id == p.user_id,
        Audit.action == _GENERATED, Audit.data['request_id'].as_string() == str(request_id)))
    if not saved:
        return {'saved': False}
    app = load_app(db, p, saved.object_id, release_id=saved.data['release_id'])
    _need(app.get('execution') == 'agents', _MISSING, 404)
    return dict(saved=True, id=app['id'], name=app['name'], release_number=app['release_number'],
                current=app['release_id'] == app['active_release_id'])


@router.get('/{identity}/versions')
def versions(identity: str, p: P, db: DB, response: Response):
    require(p, 'admin')
    response.headers['Cache-Control'] = 'no-store'
    current = load_app(db, p, identity)
    _need(current.get('execution') == 'agents', _MISSING, 404)
    instance = scoped(db, DomainInstance, identity, p)
    ids = [current['release_id'], *instance.data.get('history', {})]
    counts = dict(db.execute(_pending(p, identity)).all())
    rows = db.scalars(select(InstanceRelease).where(InstanceRelease.workspace_id == p.workspace_id,
        InstanceRelease.instance_id == identity, InstanceRelease.id.in_(ids))
        .order_by(InstanceRelease.release_number.desc())).all()
    _need(len(rows) == len(ids))
    result = []
    for row in rows:
        app = _app(instance, row, p)
        active = row.id == current['release_id']
        changes = [] if active else compare(current, app)
        reason = None
        if not active:
            if not _unchanged_assignments(app['roles'], current['roles']):
                reason = '岗位人员已变更，请核对后重新发布'
            elif current['roles'] != app['roles'] and counts:
                reason = '仍有任务使用现有岗位，请办结后再回退'
            elif not changes and current['businesses'] == app['businesses']:
                reason = '与当前配置相同'
        result.append(dict(changes=changes, restorable=not active and not reason, reason=reason,
            context=context_summary(row.data['snapshot']), release_id=row.id, release_number=row.release_number,
            created_at=row.created_at.astimezone(timezone.utc).isoformat(), active=active,
            name=app['name'], domain=app['domain'], pending_count=counts.get(row.id, 0),
            restored_from=row.data['snapshot'].get('publication', {}).get('restored_from'),
            businesses=[{'name': b['name'], 'key': b['key']} for b in app['businesses']]))
    return result


@router.post('/{identity}/restore')
def restore(identity: str, body: Restore, p: P, db: DB, response: Response):
    require(p, 'admin')
    response.headers['Cache-Control'] = 'no-store'
    request_hash = digest({'restore': identity, **body.model_dump(mode='json')})
    saved = _receipt(db, p, body.request_id, request_hash)
    if saved:
        return saved
    target = _existing(db, p, identity, body.base_release_id)
    source_id = str(body.source_release_id)
    _need(source_id in target[0].data.get('history', {}), '请选择此应用的历史版本。', 409)
    source = load_app(db, p, identity, for_write=True, release_id=source_id)
    _need(_unchanged_assignments(source['roles'], target[2]['roles']),
          '原岗位授权已变更，请核对当前人员后重新发布。')
    old = scoped(db, InstanceRelease, source_id, p)
    frozen = {**_content(old.data['snapshot']), 'roles': source['roles'], 'actor_id': p.user_id}
    result = _append(db, p, target, frozen, old.data['configuration_revision'], source['release_number'])
    return _finish(db, p, body.request_id, request_hash, *result)

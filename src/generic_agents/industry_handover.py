"""Administrative handover of interrupted duties, never a new release or signature."""
from uuid import UUID

from fastapi import APIRouter, Response
from pydantic import Field
from sqlalchemy import select

from .contracts import Contract, digest
from .industry_automation import settings_for
from .industry_flight import ensure_can_publish
from .industry_observation import IndustryObservationGrant
from .industry_preview import _ACTIVE, _app, _check_reviewers, _member_names, _need
from .industry_sources import IndustrySourceGrant
from .industry_task_models import IndustryTask
from .fire_joint_dispatch import independent
from .industry_tasks import _current
from .industry_versions import _content
from .models import Audit, DomainInstance, InstanceRelease, Membership, User
from .services import audit, require, scoped
from .setup_api import DB, P
from .setup_trial import _edges

router = APIRouter(prefix='/api/industry-apps')
_ACTION = 'industry.role.transferred'
_CHANGED = '岗位、人员或在办任务已变化，请刷新后重新核对。'


class Handover(Contract):
    request_id: UUID
    role: str = Field(min_length=1, max_length=100, pattern=r'^[^\x00]+$')
    to: UUID
    token: str = Field(pattern=r'^[0-9a-f]{64}$')
    reason: str = Field(min_length=1, max_length=300, pattern=r'^[^\x00]+$')


def _scope(db, p, app_id, *, lock=False):
    require(p, 'admin')
    instance = scoped(db, DomainInstance, app_id, p, lock)
    _need(instance.status == _ACTIVE, '请先启用智能体办理。')
    _member_names(db, p, set(), lock=lock)
    return instance


def _granted(db, p, app):
    from .industry_aircraft_gateway import IndustryAircraftLink
    blockers = []
    if db.scalar(select(IndustryAircraftLink.id).filter_by(
            workspace_id=p.workspace_id, app_id=app['id'], release_id=app['release_id'], enabled=True)):
        blockers.append('飞行服务')
    if settings_for(db, app, p.workspace_id).reasoning_model_id:
        blockers.append('云端研判')
    for model, name in [(IndustryObservationGrant, '监测来源'), (IndustrySourceGrant, '公开画面')]:
        if db.scalar(select(model.id).filter_by(
                workspace_id=p.workspace_id, app_id=app['id'], release_id=app['release_id'], bound=True).limit(1)):
            blockers.append(name)
    return blockers


def _snapshot(db, p, instance, *, lock=False):
    # Transfer the right to restore a linked intake as well, without assigning
    # a second duty or reopening either alarm. Never transfer a signed task.
    tasks = select(IndustryTask, independent()).where(
        IndustryTask.workspace_id == p.workspace_id, IndustryTask.app_id == instance.id,
        IndustryTask.status != 'completed').order_by(IndustryTask.id)
    people = select(User.id, User.username, Membership.role, User.active).join(
        Membership, Membership.user_id == User.id).where(
        Membership.workspace_id == p.workspace_id).order_by(User.id)
    if lock:
        tasks = tasks.with_for_update()
        people = people.with_for_update(read=True)
    active = {uid: dict(id=uid, name=name, role=role) for uid, name, role, live in db.execute(people)
              if live and role in ('admin', 'operator')}
    pending = db.execute(tasks).all()
    rows = [row for row, separate in pending if separate]
    ids = {instance.active_release_id, *(row.release_id for row, _ in pending)}
    releases = db.scalars(select(InstanceRelease).filter_by(
        workspace_id=p.workspace_id, instance_id=instance.id).where(
        InstanceRelease.id.in_(ids)).order_by(InstanceRelease.release_number)).all()
    _need(len(releases) == len(ids), _CHANGED)
    versions = {r.id: _app(instance, r, p) for r in releases}
    current = versions[instance.active_release_id]
    lost = {k: actor for k, actor in current['roles'].items()
            if active.get(actor['user_id'], {}).get('name') != actor['username']}
    affected = {k: [] for k in lost}
    for row in rows:
        app = versions[row.release_id]
        _, step, owner = _current(app, row)
        role = step.get('support_role') or step['role']
        if role in lost and owner == lost[role]:
            affected[role].append(row)
    duties = []
    for role, actor in sorted(lost.items()):
        impacted = affected[role]
        editions = [v['release_number'] for v in versions.values() if v['roles'].get(role) == actor]
        token = digest(dict(instance=instance.id, revision=instance.version, role=role, actor=actor,
                            releases=editions, candidates=active,
                            pending=[[t.id, t.version, t.current_step_id] for t in impacted]))
        duties.append(dict(role=role, name=actor['username'], versions=editions, token=token,
                           open=len(impacted), accepted=sum(t.accepted_by is not None for t in impacted),
                           tasks=[t.title for t in impacted[:5]]))
    events = db.scalars(select(Audit).filter_by(workspace_id=p.workspace_id,
        action=_ACTION, object_id=instance.id).order_by(Audit.created_at.desc(), Audit.id).limit(10))
    recent = [dict(at=e.created_at, request_id=e.data['request_id'], role=e.data['role'],
                   before=e.data['before']['username'],
                   after=e.data['after']['username'], reason=e.data['reason'], reopened=e.data['reopened'],
                   approver=e.data['approver']) for e in events]
    info = dict(duties=duties, members=list(active.values()) if lost else [],
                blockers=_granted(db, p, current) if lost else [], recent=recent, actor=p.user_id)
    return info, versions, affected, rows


@router.get('/{app_id}/handovers')
def directory(app_id: str, p: P, db: DB, response: Response):
    response.headers['Cache-Control'] = 'private, no-store'
    return _snapshot(db, p, _scope(db, p, app_id))[0]


def _check_prior_signer(app, row, role, successor):
    # Signing history outlives an assignment. Do not strand an independent
    # review even when intervening automated steps have not yet completed.
    latest = next((r.get('user_id') for r in reversed(row.history)
                   if r.get('agent', '人工确认') == '人工确认'), None)
    if latest != successor:
        return
    steps, current, _ = _current(app, row)
    by_id = {s['id']: s for s in steps}
    edges = _edges(steps)
    pending, seen = [current['id']], set()
    while pending:
        key = pending.pop()
        if key in seen:
            continue
        seen.add(key)
        step = by_id[key]
        if step['agent'] == '人工确认':
            _need(not (step.get('independent_review') and step['role'] == role),
                  '接手人已签署前一步，请另选独立审核人。', 422)
        else:
            pending.extend(target for (source, _), target in edges.items() if source == key and target)


@router.post('/{app_id}/handovers')
def transfer(app_id: str, body: Handover, p: P, db: DB, response: Response):
    response.headers['Cache-Control'] = 'private, no-store'
    instance = _scope(db, p, app_id, lock=True)
    signature = digest(body.model_dump(mode='json'))
    request_id = str(body.request_id)
    receipt = db.scalar(select(Audit).filter_by(workspace_id=p.workspace_id,
        action=_ACTION, object_id=app_id).where(Audit.data['request_id'].astext == request_id))
    if receipt:
        _need(receipt.actor_id == p.user_id and receipt.data['signature'] == signature, _CHANGED)
        return receipt.data['result']
    _need(body.reason.strip(), '请填写交接原因。', 422)
    info, versions, affected, rows = _snapshot(db, p, instance, lock=True)
    duty = next((d for d in info['duties'] if d['role'] == body.role), None)
    member = next((m for m in info['members'] if m['id'] == str(body.to)), None)
    _need(duty and member and duty['token'] == body.token, _CHANGED)
    _need(not info['blockers'], '岗位交接前请先取消原授权。')
    current = versions[instance.active_release_id]
    before = current['roles'][body.role]
    after = {'user_id': member['id'], 'username': member['name']}
    transfers = dict(instance.data.get('role_transfers', {}))
    for rid, app in versions.items():
        if app['roles'].get(body.role) != before:
            continue
        ensure_can_publish(db, p, app, handover=True)
        proposed = {**app['roles'], body.role: after}
        for business in app['businesses']:
            _check_reviewers(business, proposed)
        transfers[rid] = {**transfers.get(rid, {}), body.role: after}

    for row in rows:
        app = versions[row.release_id]
        if app['roles'].get(body.role) == before:
            _check_prior_signer(app, row, body.role, member['id'])

    for row in affected[body.role]:
        audit(db, p, 'industry.task.handover', row.id, dict(app_id=app_id, release_id=row.release_id,
              step_id=row.current_step_id, previous_signer=row.accepted_by, request_id=request_id,
              accepted_at=row.accepted_at.isoformat() if row.accepted_at else None,
              to=member['id'], version=row.version, saved_photos=list(row.attachment_ids)))
        # No signed history or saved draft field is edited here. The new
        # assignee must accept before any saved fields or photos become visible.
        row.status, row.accepted_by, row.accepted_at = 'pending', None, None
        row.version += 1
    updated = {**current['roles'], body.role: after}
    release = scoped(db, InstanceRelease, instance.active_release_id, p)
    content = {**_content(release.data['snapshot']), 'roles': updated}
    instance.data = {**instance.data, 'role_transfers': transfers, 'content_hash': digest(content),
                     'members': sorted({actor['user_id'] for actor in updated.values()})}
    instance.version += 1
    result = dict(saved=True, role=body.role, reopened=duty['accepted'], open=duty['open'])
    approver = next(m['name'] for m in info['members'] if m['id'] == p.user_id)
    audit(db, p, _ACTION, instance.id, dict(request_id=request_id, signature=signature, result=result,
          before=before, after=after, role=body.role, approver=approver, reason=body.reason.strip(),
          versions=duty['versions'], reopened=duty['accepted']))
    db.commit()
    return result

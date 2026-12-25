"""First visible duty-page title. This is neither a read nor a task acceptance."""
from datetime import datetime
import hmac
from uuid import UUID

from fastapi import HTTPException
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import aliased

from .contracts import Contract, digest
from .industry_automation import IndustryAlarm
from .industry_camera_reports import _ACTION as CAMERA_REPORT
from .industry_incidents import _waiting
from .industry_preview import load_task_app
from .industry_task_models import IndustryTask
from .models import Audit, Observation, now
from .services import audit

_ACTION = 'industry.alert.shown'
_TTL = 20


class DisplayReceipt(Contract):
    task_id: UUID
    display_token: str = Field(pattern=r'^[0-9]{10}\.[0-9a-f]{64}$')


def shown_at(db, workspace_id, task_id, signal_id) -> datetime | None:
    receipt = display_receipt(db, workspace_id, task_id, signal_id)
    return receipt.created_at if receipt else None


def display_receipt(db, workspace_id, task_id, signal_id):
    return db.scalar(select(Audit).where(
        Audit.workspace_id == workspace_id, Audit.object_id == task_id, Audit.action == _ACTION,
        Audit.data['signal_id'].as_string() == signal_id).order_by(Audit.created_at).limit(1))


def _openings(db, workspace, app_id, ids, *, pending=True):
    """Only the camera signal that opened the task, never a later linked frame."""
    photo = aliased(Audit)
    query = (select(IndustryTask.id, IndustryTask.version, IndustryTask.release_id,
                             IndustryAlarm.signal_id, Audit.id)
        .join_from(IndustryTask, IndustryAlarm, IndustryAlarm.task_id == IndustryTask.id)
        .join(Audit, Audit.object_id == IndustryTask.id)
        .join(Observation, Observation.id == IndustryAlarm.signal_id)
        .join(photo, photo.object_id == Observation.id)
        .where(IndustryTask.id.in_(ids), IndustryTask.workspace_id == workspace, IndustryTask.app_id == app_id,
               IndustryTask.urgent.is_(True),
               IndustryAlarm.workspace_id == workspace, IndustryAlarm.release_id == IndustryTask.release_id,
               Audit.workspace_id == workspace, Audit.action == 'industry.alert.created',
               Audit.data['app_id'].as_string() == app_id,
               Audit.data['signal_id'].as_string() == IndustryAlarm.signal_id,
               Observation.workspace_id == workspace, photo.workspace_id == workspace, photo.action == CAMERA_REPORT,
               photo.data['app'].as_string() == app_id, photo.data['release'].as_string() == IndustryTask.release_id,
               photo.data['input_hash'].as_string() == Observation.data['input_hash'].as_string()))
    if pending:
        # Reassignments can reset a task to pending, even if it was already
        # signed for. The same guard applies when issuing and consuming a token.
        prior = aliased(Audit)
        closed = select(prior.id).where(prior.workspace_id == workspace,
            prior.object_id == IndustryTask.id,
            prior.action.in_(('industry.task.accept', 'industry.task.handover'))).exists()
        from .fire_joint_dispatch import independent
        query = query.where(independent(), IndustryTask.status == 'pending', IndustryTask.history == [],
                            IndustryTask.accepted_at.is_(None), ~closed)
    origins = {}
    for task, version, release, signal, opening in db.execute(query):
        # An ambiguous opening or duplicated camera report cannot establish a first display.
        origins[task] = None if task in origins else (version, release, signal, opening)
    return origins


def first_displays(db, workspace, app_id, ids, *, origins=None):
    """First visible title per duty/management surface, bound to the opening camera frame."""
    if not ids:
        return {}
    if origins is None:
        origins = _openings(db, workspace, app_id, ids, pending=False)
    if not origins:
        return {}
    receipts = db.execute(select(Audit.object_id, Audit.created_at, Audit.data).where(
        Audit.workspace_id == workspace, Audit.object_id.in_(origins.keys()),
        Audit.action == _ACTION, Audit.data['app_id'].as_string() == app_id
    ).order_by(Audit.created_at, Audit.id))
    result = {}
    for task, at, data in receipts:
        origin = origins[task]
        if not origin or (data.get('release_id'), data.get('signal_id'), data.get('opening_id')) != origin[1:]:
            continue
        viewer = data.get('viewer')
        if viewer in ('assigned', 'admin'):
            result.setdefault(task, {}).setdefault(viewer, at)
    return result


def _token(p, app_id, task_id, origin, issued):
    # The opaque authentication session id stays server-side. Nothing is written by a poll.
    value = digest([_ACTION, p.workspace_id, p.user_id, p.role, app_id, task_id, origin, issued])
    return f'{issued}.' + hmac.digest(p.session_id.encode(), value.encode(), 'sha256').hex()


def offer_displays(db, p, app, feed, allowed):
    # Several cameras may open tasks between polls. Only pinning the newest
    # hides its siblings behind the older queue, even on the first page.
    page = {v['id']: v for v in allowed if v['alert']['stage'] == 'intake'}
    if not page:
        return feed
    app_id = app['id']
    origins = _openings(db, p.workspace_id, app_id, page.keys())
    if origins:
        from .fire_camera_pairs import pending_intervals
        pending_intervals(db,p,app,page,origins)
        recorded = first_displays(db, p.workspace_id, app_id, page, origins=origins)
        issued = int(now().timestamp())
        for task, origin in origins.items():
            viewer = 'assigned' if page[task]['can_handle'] else 'admin'
            if origin and page[task]['version'] == origin[0] and viewer not in recorded.get(task, {}):
                page[task]['display_token'] = _token(p, app_id, task, origin, issued)
        # Keep the existing order, including escalation priority, and offer
        # only one extra title. Polls cannot advance it without a real receipt.
        for task,item in page.items():
            if task != feed['recent']['id'] and item.get('display_token'):
                feed['also_pending'] = item
                break
    return feed


def record_display(db, p, app_id, body, current):
    task_id = str(body.task_id)
    stale = HTTPException(409, '告警已更新。')
    # Serialize competing tabs with each other and with acceptance or transfer.
    row = db.scalar(select(IndustryTask).filter_by(workspace_id=p.workspace_id, app_id=app_id,
        id=task_id).with_for_update())
    if not row:
        raise HTTPException(404, '当前应用没有这项任务。')
    app = load_task_app(db, p, app_id, task_id)
    if (not row.urgent or not _waiting(app, row)
            or app['coordination'][row.business_key][row.current_step_id] != 'intake'):
        raise stale
    assigned = current(app, row)[2]['user_id'] == p.user_id
    if not assigned and p.role != 'admin':
        raise HTTPException(403, '当前岗位无权查看此告警。')
    issued = int(body.display_token[:10])
    if not 0 <= int(now().timestamp()) - issued < _TTL:
        raise stale
    origin = _openings(db, p.workspace_id, app_id, [task_id]).get(task_id)
    if not origin or not hmac.compare_digest(body.display_token, _token(p, app_id, task_id, origin, issued)):
        raise stale
    version, release, signal, opening = origin
    viewer = 'assigned' if assigned else 'admin'
    recorded = first_displays(db, p.workspace_id, app_id, [task_id], origins={task_id: origin})
    if viewer not in recorded.get(task_id, {}):
        audit(db, p, _ACTION, task_id, dict(app_id=app_id, release_id=release, signal_id=signal,
                                          viewer=viewer,
                                          opening_id=opening, version=version, step_id=row.current_step_id))
    db.commit()
    return {'ok': True}

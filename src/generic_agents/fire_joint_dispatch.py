"""A reversible intake decision, independent of image labels and the signed task history."""
from datetime import timezone

from fastapi import HTTPException
from sqlalchemy import func, or_, select

from .industry_task_models import FireDispatchGroup as Group, IndustryTask, IndustryIncident
from .models import Audit
from .services import audit

_STALE = '处置安排已变化，请重新核对。'


def independent(task=IndustryTask):
    """A linked intake remains readable but cannot receive a second assignment."""
    return ~select(Group.id).where(Group.secondary_id == task.id, Group.workspace_id == task.workspace_id,
        Group.app_id == task.app_id, Group.release_id == task.release_id).correlate_except(Group).exists()


def groups(db, workspace, app_id, ids):
    if not ids:
        return {}
    rows = db.scalars(select(Group).where(Group.workspace_id == workspace, Group.app_id == app_id,
        or_(Group.primary_id.in_(ids), Group.secondary_id.in_(ids))))
    return {key:g for g in rows for key in (g.primary_id, g.secondary_id)}


def guard(db, task):
    if db.scalar(select(Group.id).filter_by(workspace_id=task.workspace_id, app_id=task.app_id,
            release_id=task.release_id, secondary_id=task.id)):
        raise HTTPException(409, '本次报警已合并处置，请打开主任务。')


def _owner(app, task, current):
    if (task.status == 'completed'
            or app['coordination'].get(task.business_key, {}).get(task.current_step_id) != 'intake'):
        return None
    return current(app, task)[2]['user_id']


def _split_allowed(p, app, secondary, current):
    return secondary.status == 'pending' and _owner(app, secondary, current) == p.user_id


def describe(db, p, app, task, current, result, links):
    link = links.get(task.id)
    if not link or link.release_id != task.release_id:
        return
    primary = task.id == link.primary_id
    child = db.get(IndustryTask, link.secondary_id) if primary else task
    if not child or (child.workspace_id, child.app_id, child.release_id, child.business_key) != (
            p.workspace_id, app['id'], task.release_id, task.business_key):
        raise HTTPException(409, _STALE)
    at = link.created_at.astimezone(timezone.utc).isoformat()
    result['dispatch_group'] = dict(role='primary' if primary else 'secondary',
        primary=link.primary_id, secondary=link.secondary_id, joined_at=at, seconds=link.seconds,
        cross_camera=link.cross_camera, can_split=_split_allowed(p, app, child, current))
    if not primary:
        result.update(can_handle=False, current_step_name='已合并处置')
    alert = result.get('alert')
    if alert:
        if not primary:
            alert.update(waiting=False, deadline_at=None)
        alert['timeline'].append(dict(label='合并处置', at=at, role=''))
        alert['timeline'].sort(key=lambda event:event['at'])


def _untouched(db, row):
    from .industry_automation import IndustryAlarm, work_for
    from .industry_coordination import _record
    from .industry_desk import IndustryDeskRecord
    incident = db.scalar(select(IndustryIncident).filter_by(workspace_id=row.workspace_id, task_id=row.id))
    coord = _record(db, row)
    if (row.status != 'pending' or row.history or row.accepted_by or row.note or row.attachment_ids
            or row.condition_met is not None or (incident and incident.reports)
            or (coord and coord.draft) or work_for(db, row)):
        return False
    if db.scalar(select(Audit.id).filter_by(workspace_id=row.workspace_id, object_id=row.id)
                 .where(Audit.action.in_(['industry.task.accept','industry.task.handover'])).limit(1)):
        return False
    if db.scalar(select(IndustryDeskRecord.id).filter_by(workspace_id=row.workspace_id, app_id=row.app_id,
                 task_id=row.id, kind='place').limit(1)):
        return False
    return db.scalar(select(func.count(IndustryAlarm.id)).where(IndustryAlarm.workspace_id == row.workspace_id,
        IndustryAlarm.release_id == row.release_id, IndustryAlarm.task_id == row.id)) == 1


def offer(db, p, app, first, second, current, view, hashes, decision):
    """A label never changes dispatch. Require another explicit, current two-task confirmation."""
    a, b = first[0], second[0]
    links = groups(db, p.workspace_id, app['id'], [a.id, b.id])
    link = links.get(b.id)
    if link and link.secondary_id == b.id and link.primary_id == a.id:
        view['can_edit'] = False
        view['dispatch'] = dict(state='joined', primary=a.id, secondary=b.id,
                                can_change=_split_allowed(p, app, b, current))
        return
    if (links or not decision or decision.data.get('decision') != 'same'
            or not view['items'] or decision.data.get('images') != hashes
            or decision.data.get('release') != b.release_id or decision.data.get('app') != app['id']
            or decision.data.get('frames') != [first[1].id, second[1].id]
            or a.status not in ('pending','in_progress') or b.status != 'pending'
            or _owner(app, a, current) != p.user_id or _owner(app, b, current) != p.user_id
            or not _untouched(db, b)):
        return
    view['dispatch'] = dict(state='available', primary=a.id, secondary=b.id, can_change=True)


def apply(db, p, app, first, second, body, view, last):
    a, b = first[0], second[0]
    join = body.decision == 'join'
    state = view.get('dispatch') or {}
    if not view['can_edit'] and state.get('state') != 'joined':
        raise HTTPException(403, '请由接警负责人办理。')
    if not state.get('can_change'):
        raise HTTPException(403 if state else 409, _STALE)
    if view['token'] != body.token or state['state'] != ('available' if join else 'joined'):
        raise HTTPException(409, _STALE)
    if join:
        from .fire_camera_pairs import _available
        if not _available(db, p, app, first, second):
            raise HTTPException(409, '原图已不可用，请先核对报警记录。')
        link = Group(workspace_id=p.workspace_id, app_id=app['id'], release_id=a.release_id,
                     primary_id=a.id, secondary_id=b.id, comparison_id=last.id,
                     cross_camera=first[1].source_id != second[1].source_id,
                     seconds=round(abs(second[1].observed_at-first[1].observed_at).total_seconds()))
        db.add(link)
        db.flush()
    else:
        link = groups(db, p.workspace_id, app['id'], [b.id])[b.id]
        db.delete(link)
    record(db, p, app, a, b, body, link, [first[1].id, second[1].id])


def record(db, p, app, a, b, body, link, frames):
    join = body.decision == 'join'
    # No step is signed, no clock is reset, and no alarm is reassigned.
    b.version += 1
    audit(db, p, 'industry.fire.joined' if join else 'industry.fire.split', b.id,
          dict(app_id=app['id'], release_id=a.release_id, primary=a.id, group=link.id,
               comparison=link.comparison_id, version=b.version, request=str(body.request_id),
               frames=frames))
    db.flush()


def recovery(db, p, app, task, peer, current, body, signature, receipt):
    """Restore a confirmed link after access to pictures has ended. Never load a photo."""
    from .contracts import digest
    from .industry_task_models import IndustryTaskRequest

    link = groups(db, p.workspace_id, app['id'], [task.id]).get(task.id)
    token = digest(['restore', p.workspace_id, p.user_id, app['id'], task.release_id,
                    task.id, task.version, peer.id, peer.version, link.id if link else None])
    result = dict(items=[], token=token, decision=None, decided_at=None, can_edit=False)
    if not link or {link.primary_id, link.secondary_id} != {task.id, peer.id}:
        return result if receipt else None
    a, b = (task, peer) if task.id == link.primary_id else (peer, task)
    if link.release_id != a.release_id or b.release_id != a.release_id or a.business_key != b.business_key:
        return None
    allowed = _split_allowed(p, app, b, current)
    if not body or receipt:
        result.update(decision='same', cross_camera=link.cross_camera,
                      dispatch=dict(state='joined', primary=a.id, secondary=b.id, can_change=allowed))
        return result
    if not allowed:
        raise HTTPException(403, '请由接警负责人办理。')
    if body.decision != 'split' or body.token != token:
        raise HTTPException(409, _STALE)
    db.delete(link)
    record(db, p, app, a, b, body, link, [])
    db.add(IndustryTaskRequest(workspace_id=p.workspace_id, app_id=app['id'], task_id=b.id,
                               actor_id=p.user_id, request_id=str(body.request_id), request_hash=signature))
    db.commit()
    return result

"""Administrative checks for an existing application. Never run inference or mutate grants."""
from datetime import datetime, timedelta
from statistics import median

from fastapi import APIRouter, HTTPException, Response
from sqlalchemy import and_, case, func, select

from .industry_automation import IndustryWork, settings_for
from .industry_incidents import ACK_WINDOW, _started, _waiting, is_smoke
from .industry_observation import _active, _grants, _read, _recipients, _valid
from .industry_preview import load_app, _validate_source
from .industry_reasoning import reasoning_models
from .industry_task_models import IndustryIncident, IndustryTask
from .industry_tasks import _business
from .models import Membership, User, now
from .services import require
from .setup_api import DB, P

router = APIRouter(prefix='/api/industry-apps')


def _staff(db, p, app, opt):
    people = {uid: (name, role) for uid, name, role in db.execute(
        select(User.id, User.username, Membership.role).join(Membership, Membership.user_id == User.id)
        .where(Membership.workspace_id == p.workspace_id, User.active.is_(True),
               Membership.role.in_(['operator', 'admin'])))}
    inactive = [role for role, actor in app['roles'].items()
                if people.get(actor['user_id'], (None,))[0] != actor['username']]
    assigned = {actor['user_id'] for role, actor in app['roles'].items() if role not in inactive}
    admins = {uid for uid, (_, role) in people.items() if role == 'admin'}
    steps = [s for b in app['businesses'] for s in b['steps']]
    codes = {(b.get('sheet') or {}).get('code') for b in app['businesses']}
    return dict(roles=len(app['roles']), people=len(assigned), inactive=inactive,
                owner_valid=opt.owner_id in admins, admins=len(admins),
                independent=sum(bool(s.get('independent_review')) for s in steps),
                dispatch=bool(codes & {'smoke', 'response'}))


def _monitoring(db, p, app, enabled, revision, at):
    # Use the same checks as the worker, including receipt and age. Never join
    # public reference images or replay data into an operational result.
    grants = list(db.scalars(_grants(p, app).filter_by(bound=True)))
    readings = {v['grant_id']: v for v in _read(db, p, app, checking=True)} if enabled and grants else {}
    # A batch can select a valid alarm photo and then lose sight of the area.
    # Preserve that photo for the incident but do not count current coverage.
    from .industry_video import IndustryVideoWatch as Watch, freshness
    from .fire_visibility import ISSUE_TEXT
    cameras = {g.id: g.version for g in grants if g.data['source'] == 'camera'}
    shifted = set()
    unverified = set()
    limited = {}
    if enabled and cameras:
        for watch in db.scalars(select(Watch).filter_by(workspace_id=p.workspace_id, enabled=True)
                                .where(Watch.grant_id.in_(list(cameras)))):
            if watch.data.get('grant') != cameras[watch.grant_id] or watch.data.get('automation') != revision:
                continue
            latest = watch.data.get('latest') or {}
            problem = {'missing':'信号中断', 'returning':'画面恢复待确认'}.get(latest.get('signal_status'))
            if not problem:
                problem = ISSUE_TEXT.get(latest.get('last_picture_issue'))
            if latest.get('last_view_changed'):
                shifted.add(watch.grant_id)
            elif latest.get('view_check') in ('unconfirmed', 'transition', 'failed'):
                unverified.add(watch.grant_id)
            elif problem:
                stamp, delayed = freshness(watch.data, at)
                reading = readings.get(watch.grant_id)
                if stamp and reading and datetime.fromisoformat(reading['observed_at']) > datetime.fromisoformat(stamp):
                    continue
                # Do not revert to a previous clear reading on expiry.
                limited[watch.grant_id] = (stamp, None if delayed else problem)
    result = []
    for grant in grants:
        available = _valid(db, p, grant)
        reading = readings.get(grant.id) if available else None
        keys = _recipients(app, grant.data) if available else []
        targets = [b['name'] for b in app['businesses'] if b['key'] in keys]
        stamp, problem = limited.get(grant.id, (None, None))
        state = ('invalid' if not available else 'unassigned' if not targets else 'paused' if not enabled else
                 'view_changed' if grant.id in shifted or (reading and reading.get('view_changed')) else
                 'view_unverified' if grant.id in unverified or (reading and reading.get('view_unverified')) else
                 'picture_limited' if problem else 'missing' if grant.id in limited else
                 'picture_review' if reading and reading.get('picture_issue') else
                 'missing' if not reading else 'current' if reading['metric_ok'] else 'invalid_metric')
        result.append(dict(state=state, source=grant.data['source'], businesses=targets,
                           subject=grant.data['subject'] if available else None,
                           observed_at=stamp if state=='picture_limited' else
                           reading['observed_at'] if reading and state!='missing' else None,
                           **({'picture_issue':problem} if state=='picture_limited' else {}),
                           smoke=grant.data['metric'] != 'anomaly'))
    return sorted(result, key=lambda v: (v['state'] == 'current', v['subject'] or '', v['source']))


def _activity(db, p, app, at):
    task = IndustryTask
    scope = (task.workspace_id == p.workspace_id, task.app_id == app['id'],
             task.release_id == app['release_id'])
    recent = (*scope, task.created_at >= at - timedelta(days=30), task.created_at <= at)
    total, closed = db.execute(select(func.count(), func.count().filter(task.status == 'completed'))
                               .select_from(task).where(*recent)).one()
    smoke = [b['key'] for b in app['businesses'] if is_smoke(app, b['key'])]
    samples, incidents, escalated = [], 0, 0
    # One observation per event, regardless of how many reports it received.
    if smoke:
        query = select(task.created_at, task.accepted_at, task.current_step_id, task.business_key,
                       task.history[0]['accepted_at'].as_string(), IndustryIncident.escalations).outerjoin(
            IndustryIncident, and_(IndustryIncident.workspace_id == p.workspace_id,
                                   IndustryIncident.task_id == task.id)).where(*recent, task.business_key.in_(smoke))
        for started, accepted, step, key, first, notices in db.execute(query):
            incidents += 1
            escalated += int(bool(notices))
            intake = app['coordination'][key].get(step) == 'intake'
            received = datetime.fromisoformat(first) if first else accepted if intake else None
            if received and started <= received <= at:
                samples.append((received - started).total_seconds())
    # Include older work in the open list even when outside the 30-day cohort.
    work = IndustryWork
    q = select(task, work.state, func.count().over()).outerjoin(work, and_(
        work.workspace_id == p.workspace_id, work.app_id == app['id'],
        work.release_id == task.release_id, work.task_id == task.id,
        work.step_id == task.current_step_id)).where(*scope, task.status != 'completed').order_by(
            task.urgent.desc(), case((work.state == 'failed', 0), (work.state == 'needs_input', 1), else_=2),
            task.created_at, task.id).limit(12)
    items, count = [], 0
    for row, state, count in db.execute(q):
        biz = _business(app, row.business_key)
        step = next(s for s in biz['steps'] if s['id'] == row.current_step_id)
        since = _started(row)
        overdue = _waiting(app, row) and since + ACK_WINDOW <= at
        items.append(dict(id=row.id, title=row.title, step=step['name'],
                          role=step.get('support_role') or step['role'], since=since,
                          status='overdue' if overdue else state or row.status))
    historical = db.scalar(select(func.count()).select_from(task).where(
        task.workspace_id == p.workspace_id, task.app_id == app['id'],
        task.release_id != app['release_id'], task.status != 'completed'))
    return dict(open_count=count, older_open=historical, items=items, created=total, closed=closed,
                smoke_count=incidents, received=len(samples), escalated=escalated,
                median_seconds=round(median(samples)) if samples else None)


@router.get('/{app_id}/operations')
def check_operations(app_id: str, p: P, db: DB, response: Response):
    require(p, 'admin')
    response.headers['Cache-Control'] = 'no-store'
    app = load_app(db, p, app_id)
    _active(app)
    opt = settings_for(db, app, p.workspace_id)
    at = now()
    staff = _staff(db, p, app, opt)
    source_valid = True
    try:
        _validate_source(db, p, app['source'])
    except HTTPException:
        source_valid = False
    allowed = source_valid and staff['owner_valid'] and not staff['inactive']
    heartbeat = ('paused' if not opt.enabled else 'blocked' if opt.issue or not allowed else
                 'unseen' if not opt.checked_at else
                 'late' if not timedelta(0) <= at - opt.checked_at <= timedelta(minutes=3) else 'recent')
    model = ('local' if not opt.reasoning_model_id else
             'configured' if any(m['id'] == opt.reasoning_model_id for m in reasoning_models(db, p))
             else 'unavailable')
    return dict(release=app['release_number'], checked_at=at, worker=heartbeat,
                heartbeat_at=opt.checked_at, source_valid=source_valid, staff=staff, model=model,
                feeds=_monitoring(db, p, app, bool(opt.enabled and allowed), opt.revision, at),
                smoke_workflow=any(is_smoke(app, b['key']) for b in app['businesses']),
                activity=_activity(db, p, app, at))

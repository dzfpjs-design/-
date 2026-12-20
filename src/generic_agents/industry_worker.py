"""Scoped job runner. Each unit of work and its receipt commit together."""
from dataclasses import dataclass
from datetime import timedelta
import logging

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import engine
from .industry_automation import IndustryAlarm, IndustryAutomation, IndustryWork, enqueue, work_for
from .industry_incidents import ACK_WINDOW, has_later_alarm, match_alarm, escalate
from .industry_coordination import _create_coordination
from .industry_execution import InputNeeded, ModelPending, execute, _observed
from .industry_observation import IndustryObservationGrant, list_smoke_signals, read_observations
from .industry_preview import _ACTIVE, _app, _member_names, _validate_source, load_app
from .industry_sheets import create_sheet
from .industry_task_models import IndustryTask
from .fire_joint_dispatch import independent
from .industry_tasks import _one
from .models import DomainInstance, InstanceRelease, now
from .services import audit


@dataclass(frozen=True)
class _Authority:
    # A revocable release grant, not a browser session or human signature.
    workspace_id: str
    user_id: str
    role: str = 'admin'


def _authorized(db, p, instance, opt, *, release_id=None):
    release = db.scalar(select(InstanceRelease).where(InstanceRelease.id == (release_id or opt.release_id),
                        InstanceRelease.instance_id == instance.id,
                        InstanceRelease.workspace_id==p.workspace_id).with_for_update(read=True))
    if not release:
        raise HTTPException(409)
    app = _app(instance, release, p)
    if app.get('execution')!='agents':
        raise HTTPException(409)
    _validate_source(db,p,app['source'])
    members = _member_names(db,p,{r['user_id'] for r in app['roles'].values()},lock=False,worker=True)
    if any(members[r['user_id']]!=r['username'] for r in app['roles'].values()):
        raise HTTPException(403)
    return {**app,'reasoning_model_id':opt.reasoning_model_id,'automation_revision':opt.revision}


def _alarms(db, p, app):
    business = next((b for b in app['businesses'] if b.get('sheet',{}).get('code')=='smoke'),None)
    if not business or business['key'] not in app['coordination']:
        return False
    pending = list_smoke_signals(db,p,app)
    if not pending:
        return False
    # A new version may watch the same signal. Acknowledged signals belong
    # to this application, including cases still running on earlier releases.
    old = set(db.scalars(select(IndustryAlarm.signal_id).join(
        IndustryTask, IndustryTask.id == IndustryAlarm.task_id).where(
            IndustryAlarm.workspace_id == p.workspace_id, IndustryTask.workspace_id == p.workspace_id,
            IndustryTask.app_id == app['id'], IndustryTask.release_id == IndustryAlarm.release_id,
            IndustryAlarm.signal_id.in_([s['signal_id'] for s in pending]))))
    created = 0
    # Handle earlier camera receipts before their successors during catch-up.
    for sign in sorted(pending, key=lambda item: (bool(item.get('delayed')), item['observed_at'], item['signal_id'])):
        key = sign['signal_id']
        if key in old:
            continue
        subject = sign['subject']
        # Keep every signal. A conflicting camera view needs its own intake.
        delayed=sign.get('delayed',False)
        match, association = match_alarm(db, p, app, business['key'], sign)
        new = match is None
        if match:
            row, _ = match
            row.urgent = True
        if new:
            if association in ('separate', 'different_region') and sign['source'] == 'camera' and has_later_alarm(
                    db, p, app, business['key'], sign):
                # Delivery order must not hide a second position in the same view.
                association = 'earlier_region' if association == 'different_region' else 'earlier_frame'
            prefix = {'outside_view': '单独核查 · ', 'blocked_view': '单独核查 · ',
                      'other_camera': '单独核查 · ', 'earlier_frame': '较早拍摄 · ',
                      'different_region': '单独核查 · ', 'earlier_region': '单独核查 · ',
                      'changed_view': '单独核查 · ', 'separate': '再次报警 · '}.get(association, '')
            row = IndustryTask(workspace_id=p.workspace_id,app_id=app['id'],release_id=app['release_id'],
                business_key=business['key'],created_by=p.user_id,
                title=(('烟雾警报延迟 · ' if delayed else prefix+'疑似烟雾 · ')+subject)[:300],subject=subject,
                description=('报警画面已超出有效期，请立即重新核查现场。' if delayed else
                             sign['summary']+' · '+sign['observed_at']),urgent=True,
                current_step_id=business['steps'][0]['id'])
            db.add(row)
            db.flush()
            create_sheet(db,p,app,row,None)
            _create_coordination(db,app,row)
            enqueue(db,app,row)
            if delayed and (work := work_for(db,row)):
                work.state = 'needs_input'
                work.waiting = {'message':'报警画面已过期，请补充最新现场情况。'}
        db.add(IndustryAlarm(workspace_id=p.workspace_id,release_id=row.release_id,signal_id=key,task_id=row.id))
        if delayed:
            audit(db,p,'industry.alert.delayed',row.id,
                  dict(signal_id=key,observed_at=sign['observed_at'],app_id=app['id']))
        audit(db,p,'industry.alert.created' if new else 'industry.alert.linked',row.id,
              dict(app_id=app['id'],signal_id=key,association=association,source_kind=sign['source']))
        old.add(key)
        created += 1
        if created>=20:
            break
    return bool(created)


def _waiting(db, p, app):
    # Never replace a person's active draft on arrival of a new observation.
    q = select(IndustryWork, IndustryTask).join(IndustryTask,IndustryTask.id==IndustryWork.task_id).where(
        IndustryWork.workspace_id==p.workspace_id,IndustryWork.release_id==app['release_id'],
        independent(), IndustryWork.state=='needs_input',IndustryWork.agent=='多模感知智能体',
        IndustryTask.workspace_id==p.workspace_id,IndustryTask.app_id==app['id'],
        IndustryTask.release_id==app['release_id'],IndustryTask.status=='pending',
        IndustryTask.current_step_id==IndustryWork.step_id)
    for work, row in db.execute(q):
        if (not work.waiting.get('watch') or
                app['coordination'].get(row.business_key,{}).get(work.step_id)!='observe'):
            continue
        readings = read_observations(db,p,app,row)
        if _observed(readings, {})[0]:
            work.state, work.waiting = 'queued', {}


def _handle(db, p, app, work):
    row = _one(db,app,p,work.task_id,lock=True)
    work.attempts += 1
    try:
        with db.begin_nested():
            execute(db,p,app,row,work)
        return
    except InputNeeded as exc:
        work.state,work.waiting = 'needs_input',exc.detail
    except ModelPending as exc:
        work.state = 'failed'
        work.waiting = dict(message='模型回执待核对' if str(exc)=='uncertain' else '研判模型不可用，请检查模型设置。')
    except Exception as exc:
        logging.getLogger(__name__).warning('industry step failed: %s',type(exc).__name__)
        work.state,work.waiting = 'failed',dict(message='办理未完成，请核对资料或重试。')
    row.version += 1
    audit(db,p,'industry.agent.'+work.state,row.id,dict(agent=work.agent,step_id=work.step_id,
          attempt=work.attempts,reason=work.waiting.get('message')))


def process_app(workspace_id, app_id):
    """One scheduler tick. None requests another poll after camera contention."""
    with Session(engine()) as db, db.begin():
        instance = db.scalar(select(DomainInstance).where(DomainInstance.workspace_id==workspace_id,
            DomainInstance.id==app_id,DomainInstance.status==_ACTIVE).with_for_update(skip_locked=True))
        if not instance:
            # SKIP LOCKED must not turn a busy, monitored release into a
            # three-second idle sleep. This read is only a scheduling hint.
            # The next tick still has to lock the application and reauthorize.
            grant = IndustryObservationGrant
            monitored = db.scalar(select(grant.id).join(DomainInstance,DomainInstance.id==grant.app_id)
                .where(grant.workspace_id==workspace_id,grant.app_id==app_id,grant.bound.is_(True),
                    DomainInstance.workspace_id==workspace_id,DomainInstance.status==_ACTIVE,
                    grant.release_id==DomainInstance.active_release_id,
                    grant.data['source'].as_string()=='camera',
                    grant.data['metric'].as_string()=='smoke_probability').limit(1))
            if monitored:
                return None
            return False
        opt = db.scalar(select(IndustryAutomation).where(IndustryAutomation.workspace_id==workspace_id,
            IndustryAutomation.app_id==app_id, IndustryAutomation.release_id==instance.active_release_id,
            IndustryAutomation.enabled.is_(True)).with_for_update())
        if not opt:
            return False
        q = select(IndustryWork).join(IndustryTask,IndustryTask.id==IndustryWork.task_id).where(
            IndustryWork.workspace_id==workspace_id, IndustryWork.app_id==app_id,
            IndustryTask.workspace_id==workspace_id, IndustryTask.app_id==app_id,
            independent(), IndustryTask.release_id==IndustryWork.release_id, IndustryTask.status=='pending',
            IndustryTask.current_step_id==IndustryWork.step_id, IndustryWork.state=='queued').order_by(
            IndustryTask.urgent.desc(),IndustryWork.created_at,IndustryWork.id).limit(1)
        monitor = db.scalar(select(IndustryObservationGrant.id).where(
            IndustryObservationGrant.workspace_id==workspace_id,
            IndustryObservationGrant.release_id==opt.release_id,
            IndustryObservationGrant.bound.is_(True)).limit(1))
        check_due = db.scalar(select(IndustryTask.id).where(
            IndustryTask.workspace_id == workspace_id, IndustryTask.app_id == app_id,
            independent(), IndustryTask.urgent.is_(True), IndustryTask.status == 'pending',
            IndustryTask.created_at <= now() - ACK_WINDOW).limit(1))
        if not monitor and not check_due and not db.scalar(q):
            if not opt.checked_at or now()-opt.checked_at > timedelta(minutes=1):
                opt.checked_at = now()
            return False
        p = _Authority(workspace_id, opt.owner_id)
        try:
            app = _authorized(db,p,instance,opt)
        except HTTPException:
            opt.issue='应用授权或资料已变化，请管理员核对。'
            opt.checked_at=now()
            # An unavailable assignee must not silence a pending handoff.
            # Require an active administrator and a readable, pinned release.
            # No agent, source or device may run on this path.
            if check_due:
                try:
                    _member_names(db, p, set(), lock=False, worker=True)
                    readable = load_app(db, p, app_id, release_id=opt.release_id)
                except HTTPException:
                    return False
                return escalate(db, p, readable)
            return False
        opt.issue,opt.checked_at = None,now()
        created = escalate(db, p, app) if check_due else False
        if monitor:
            created = _alarms(db,p,app) or created
            _waiting(db,p,app)
            waiting = select(IndustryWork.release_id).where(
                IndustryWork.workspace_id == workspace_id, IndustryWork.app_id == app_id,
                IndustryWork.state == 'needs_input', IndustryWork.agent == '多模感知智能体',
                IndustryWork.release_id != opt.release_id).distinct()
            for release_id in db.scalars(waiting):
                try:
                    pinned = _authorized(db, p, instance, opt, release_id=release_id)
                except HTTPException:
                    opt.issue = '旧版任务的授权或资料已变化，请管理员核对。'
                    continue
                _waiting(db, p, pinned)
        work = db.scalar(q.with_for_update())
        if work is not None:
            if work.release_id != opt.release_id:
                try:
                    app = _authorized(db, p, instance, opt, release_id=work.release_id)
                except HTTPException:
                    # A blocked historical item must not starve the live queue.
                    row = db.get(IndustryTask, work.task_id)
                    row.version += 1
                    work.state = 'failed'
                    work.waiting = {'message': '旧版任务的授权或资料已变化，请核对后重试。'}
                    opt.issue = work.waiting['message']
                    audit(db, p, 'industry.agent.failed', row.id, dict(
                        agent=work.agent, step_id=work.step_id, reason=opt.issue))
                    return True
            _handle(db,p,app,work)
        return work is not None or created


def process_workspace(workspace_id):
    """Return completed work count, or None when only a busy camera app was skipped."""
    with Session(engine()) as db:
        keys = list(db.scalars(select(IndustryAutomation.app_id).where(
            IndustryAutomation.workspace_id==workspace_id, IndustryAutomation.enabled.is_(True))))
    count = 0
    contended = False
    for key in keys:
        try:
            result = process_app(workspace_id,key)
            if result is None:
                contended = True
            elif result:
                count += 1
        except Exception as exc:
            logging.getLogger(__name__).error('industry worker: %s',type(exc).__name__)
    return None if contended and not count else count


def cycle(workspace_id, *, daily=False, once=False):
    """Run only existing, authorized observation jobs; never dispatch a device command."""
    from .worker import process_once
    from .workspace_observation_intake import workspace, reconcile_daily, deliver_pending
    workspace_id = workspace(workspace_id)
    from .fire_notice import pending_job
    urgent=pending_job(workspace_id)
    processed=bool(urgent and process_once(job_id=urgent,workspace_id=workspace_id,
                                            kinds=['process_observation'],deliver=False))
    if not processed:
        processed = process_once(workspace_id=workspace_id, kinds=['process_observation',
            'process_local_observation', 'process_reported_observation'], deliver=False)
    count = process_workspace(workspace_id)
    if urgent and processed:
        # Ensure that a busy camera cannot starve regular data intake.
        process_once(workspace_id=workspace_id,kinds=['process_observation',
            'process_local_observation','process_reported_observation'],deliver=False)
    if daily:
        reconcile_daily(workspace_id)
    if processed or daily:
        deliver_pending(workspace_id)
    from .industry_video_worker import handoff_due, kick
    # Check before kick so that a slot released during this cycle will
    # either be filled now or be picked up on the next short poll.
    handing_over = not once and handoff_due(workspace_id)
    threads = kick(workspace_id, once=once)
    from .industry_himawari_worker import kick as receive_satellite
    satellite = receive_satellite(workspace_id)
    if once:
        from time import monotonic
        from .industry_video import CONTINUOUS_SECONDS
        deadline = monotonic() + CONTINUOUS_SECONDS + 30
        for thread in threads:
            thread.join(max(0., deadline - monotonic()))
            if thread.is_alive():
                raise TimeoutError('Camera watch still running at lease expiry')
        if satellite:
            satellite.join(135)
            if satellite.is_alive():
                raise TimeoutError('Satellite reception timed out')
    return count is None or bool(count or processed or handing_over)


def run(workspace_id, *, once=False):
    from time import monotonic, sleep
    from .workspace_observation_intake import workspace
    workspace(workspace_id)
    next_daily = 0
    while True:
        try:
            due = monotonic() >= next_daily
            busy = cycle(workspace_id, daily=due, once=once)
            if due:
                next_daily = monotonic()+900
            if once:
                return
            sleep(0.25 if busy else 3)
        except Exception as exc:
            if once:
                raise
            logging.getLogger(__name__).error('industry cycle: %s',type(exc).__name__)
            sleep(10)


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description='运行工作区的观测归集与业务办理')
    parser.add_argument('--workspace', required=True)
    parser.add_argument('--once', action='store_true')
    args = parser.parse_args()
    run(args.workspace, once=args.once)

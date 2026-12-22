"""Scoped job runner. Each unit of work and its receipt commit together."""
from dataclasses import dataclass
from datetime import timedelta
import logging
from time import monotonic

from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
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


def _authorized(db, p, instance, opt, *, release_id=None, shared_lock=False):
    release = db.scalar(select(InstanceRelease).where(InstanceRelease.id == (release_id or opt.release_id),
                        InstanceRelease.instance_id == instance.id,
                        InstanceRelease.workspace_id==p.workspace_id).with_for_update(read=True))
    if not release:
        raise HTTPException(409)
    app = _app(instance, release, p)
    if app.get('execution')!='agents':
        raise HTTPException(409)
    _validate_source(db,p,app['source'],shared_lock=shared_lock)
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


@dataclass
class _CameraWait:
    """One extra wait window per workspace pass, starting on first contention."""
    deadline: float | None = None

    def acquire(self, db, query):
        if self.deadline is None:
            self.deadline = monotonic() + .12
        if monotonic() >= self.deadline:
            return None
        # Both PostgreSQL settings use milliseconds. lock_timeout applies per
        # blocker, so a statement limit also bounds overlapping camera readers.
        previous = dict(db.execute(text("""
            SELECT name, setting::integer FROM pg_settings
            WHERE name IN ('lock_timeout', 'statement_timeout')
        """)).all())
        remaining = int((self.deadline - monotonic()) * 1000)
        if remaining <= 0:
            return None
        configure = text("""
            SELECT set_config('lock_timeout', :lock_timeout, true),
                   set_config('statement_timeout', :statement_timeout, true)
        """)
        with_limits = {name: str(min(limit or remaining, remaining)) for name, limit in previous.items()}
        try:
            with db.begin_nested():
                db.execute(configure, with_limits)
                instance = db.scalar(query.with_for_update().execution_options(populate_existing=True))
                db.execute(configure, {name: str(limit) for name, limit in previous.items()})
                return instance
        except DBAPIError as exc:
            # The savepoint rollback also restores the caller's timeouts.
            if getattr(exc.orig, 'sqlstate', None) not in ('55P03', '57014'):
                raise
            return None


def process_app(workspace_id, app_id, *, camera_wait=None):
    """One scheduler tick. None requests another poll after camera contention."""
    with Session(engine()) as db, db.begin():
        active = select(DomainInstance).where(DomainInstance.workspace_id==workspace_id,
            DomainInstance.id==app_id,DomainInstance.status==_ACTIVE)
        instance = db.scalar(active.with_for_update(skip_locked=True))
        if not instance:
            # Only a current camera grant warrants joining the lock queue.
            # This hint never authorizes work. Recheck the release and all
            # grants after acquiring the same exclusive lock as the fast path.
            grant = IndustryObservationGrant
            monitored = db.scalar(select(grant.id).join(DomainInstance,DomainInstance.id==grant.app_id)
                .where(grant.workspace_id==workspace_id,grant.app_id==app_id,grant.bound.is_(True),
                    DomainInstance.workspace_id==workspace_id,DomainInstance.status==_ACTIVE,
                    grant.release_id==DomainInstance.active_release_id,
                    grant.data['source'].as_string()=='camera',
                    grant.data['metric'].as_string()=='smoke_probability').limit(1))
            if not monitored:
                return False
            instance = (camera_wait or _CameraWait()).acquire(db, active)
            if instance is None:
                return None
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
    camera_wait = _CameraWait()
    for key in keys:
        try:
            result = process_app(workspace_id,key,camera_wait=camera_wait)
            if result is None:
                contended = True
            elif result:
                count += 1
        except Exception as exc:
            logging.getLogger(__name__).error('industry worker: %s',type(exc).__name__)
    return None if contended and not count else count


_ALARM_BURST_LIMIT = 8
_ALARM_BURST_SECONDS = .2


def _alarm_burst(workspace_id):
    """Publish the first result immediately, then admit a bounded tail of urgent jobs."""
    from time import monotonic
    from .fire_notice import pending_job
    from .worker import process_once
    attempted = set()
    processed = 0
    deadline = monotonic() + _ALARM_BURST_SECONDS
    while len(attempted) < _ALARM_BURST_LIMIT:
        if attempted and monotonic() >= deadline:
            break
        urgent = pending_job(workspace_id)
        if not urgent or urgent in attempted or (attempted and monotonic() >= deadline):
            break
        attempted.add(urgent)
        try:
            # Claim each job separately. No leases are held while another
            # observation is being processed or its alarm is being published.
            claimed = process_once(job_id=urgent, workspace_id=workspace_id,
                                   kinds=['process_observation'], deliver=False)
        except Exception as exc:
            # The durable queue owns retries. Never spin on an unavailable
            # head or lose the publication turn for earlier committed jobs.
            logging.getLogger(__name__).error('alarm intake: %s', type(exc).__name__)
            continue
        if claimed:
            processed += 1
            if processed == 1:
                process_workspace(workspace_id)
                deadline = monotonic() + _ALARM_BURST_SECONDS
    if processed > 1:
        process_workspace(workspace_id)
    return processed, bool(attempted)


def cycle(workspace_id, *, daily=False, once=False, dedicated_video=False):
    """Run only existing, authorized observation jobs; never dispatch a device command."""
    from .worker import process_once
    from .workspace_observation_intake import workspace, reconcile_daily, deliver_pending
    workspace_id = workspace(workspace_id)
    alarms, attempted = _alarm_burst(workspace_id)
    # Always offer one FIFO turn, including under a continuous alarm backlog.
    ordinary = process_once(workspace_id=workspace_id, kinds=['process_observation',
        'process_local_observation', 'process_reported_observation'], deliver=False)
    processed = bool(alarms or ordinary)
    count = 0 if alarms else process_workspace(workspace_id)
    if daily:
        reconcile_daily(workspace_id)
    if processed or daily:
        deliver_pending(workspace_id)
    from .industry_video_worker import handoff_due, kick
    # Check before kick so that a slot released during this cycle will
    # either be filled now or be picked up on the next short poll.
    # Explicit external readers own camera reservations across segment boundaries.
    # A general worker would otherwise steal a channel and shorten its next read.
    handing_over = not dedicated_video and not once and handoff_due(workspace_id)
    threads = () if dedicated_video else kick(workspace_id, once=once)
    from .industry_himawari_worker import kick as receive_satellite
    satellite = receive_satellite(workspace_id)
    if once:
        from time import monotonic
        from .industry_video import STANDARD_SECONDS
        deadline = monotonic() + STANDARD_SECONDS + 30
        for thread in threads:
            thread.join(max(0., deadline - monotonic()))
            if thread.is_alive():
                raise TimeoutError('Camera watch still running at lease expiry')
        if satellite:
            satellite.join(135)
            if satellite.is_alive():
                raise TimeoutError('Satellite reception timed out')
    return count is None or bool(count or processed or attempted or handing_over)


def _expire_alarm_photos(workspace_id):
    try:
        from .fire_onset import expire
        with Session(engine()) as db, db.begin():
            # One small SKIP LOCKED batch. Bound the statement even on a
            # table lock, without relaxing a tighter database timeout.
            db.execute(text("""
                SELECT set_config(name, LEAST(NULLIF(setting::int, 0), 120)::text, true)
                FROM pg_settings WHERE name = 'statement_timeout'
            """))
            expire(db, workspace_id)
    except Exception as exc:
        logging.getLogger(__name__).warning('Alarm photo cleanup: %s', type(exc).__name__)


def run(workspace_id, *, once=False, dedicated_video=False):
    from time import monotonic, sleep
    from .workspace_observation_intake import workspace
    workspace(workspace_id)
    next_daily = 0
    next_cleanup = 0
    while True:
        try:
            due = monotonic() >= next_daily
            busy = cycle(workspace_id, daily=due, once=once, dedicated_video=dedicated_video)
            if due:
                next_daily = monotonic()+900
            # In shared mode video kick already expires these images. With
            # dedicated readers only the business worker owns this cleanup.
            if dedicated_video and monotonic() >= next_cleanup:
                _expire_alarm_photos(workspace_id)
                next_cleanup = monotonic() + 30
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
    parser.add_argument('--dedicated-video', action='store_true',
                        help='由独立视频节点负责全部摄像头，本进程继续处理告警、观测和业务')
    args = parser.parse_args()
    run(args.workspace, once=args.once, dedicated_video=args.dedicated_video)

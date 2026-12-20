"""Delivery of camera alarms is distinct from eligibility as current evidence."""
from datetime import timedelta
from types import SimpleNamespace

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .contracts import digest
from .db import engine
from .models import Audit, Job, MediaChannel, MediaGateway, Observation, VideoReadReservation
from .services import scoped


def marker(watch, grant):
    return digest([watch.workspace_id, watch.id, watch.actor_id, watch.channel_id,
                   watch.data.get('activation'), watch.data['proof'], watch.data['automation'],
                   watch.data['models'], grant.id, grant.version, grant.release_id])


def pending_job(workspace):
    """Prioritize one server-checked report or watch alarm, never the caller's flags."""
    from .industry_camera_reports import _ACTION
    watch = (Audit.action == 'industry.video.frame') & Audit.data['alarm_watch'].as_string().is_not(None)
    report = (Audit.action == _ACTION) & Audit.data['priority_alarm'].as_boolean().is_(True)
    ready = select(Job.id).join(Audit, (Audit.workspace_id == Job.workspace_id)
            & (Audit.object_id == Job.data['observation_id'].as_string())).where(
        Job.workspace_id == workspace, Job.kind == 'process_observation',
        Job.status == 'queued', Job.available_at <= func.clock_timestamp(),
        watch | report
    ).order_by(Job.available_at, Job.id).limit(1)
    with Session(engine()) as db:
        return db.scalar(ready)


def live_case(task):
    """A notice about expired footage does not delimit or absorb a live incident."""
    return ~select(Audit.id).where(Audit.workspace_id == task.workspace_id,
        Audit.object_id == task.id, Audit.action == 'industry.alert.delayed').exists()


def was_delayed(workspace, signal):
    return select(Audit.id).where(Audit.workspace_id == workspace,
        Audit.action == 'industry.alert.delayed', Audit.data['signal_id'].as_string() == signal).exists()


def tagged(workspace, grant):
    """Candidate receipts only. Both paths still require full revalidation."""
    from .industry_camera_reports import _ACTION
    watch = ((Audit.action == 'industry.video.frame') &
             (Audit.data['alarm_grant'].as_string() == grant.id) &
             Audit.data['alarm_watch'].as_string().is_not(None))
    gateway = ((Audit.action == _ACTION) & (Audit.data['gateway_grant'].as_string() == grant.id)
               & Audit.data['gateway_marker'].as_string().is_not(None))
    return select(Audit.id).where(Audit.workspace_id == workspace, Audit.object_id == Observation.id,
                                  watch | gateway).exists()


def authorized_frame(watch, grant, proof, stamp, receipt, frame):
    """Inference may finish after capture. The read itself must end on time."""
    from .industry_video import consent_matches, CONTINUOUS_SECONDS
    if not consent_matches(watch,grant,proof):
        return False
    seconds = receipt.data['receipt']['request']['seconds']
    serial = frame.get('segment_batch')
    if watch.data.get('continuous'):
        if (type(serial) is not int or not 1 <= serial <= 1 + seconds*4//5
                or seconds > min(CONTINUOUS_SECONDS,watch.data['continuous_seconds'])
                or frame.get('alarm_watch') != marker(watch,grant)):
            return False
    elif serial is not None:
        return False
    return receipt.created_at <= stamp < receipt.created_at + timedelta(seconds=seconds)


def authenticated(db, p, app, grant, obs, item):
    from .fire_sampling import is_admin
    from .industry_automation import settings_for
    from .industry_camera_reports import _ACTION, _photo, gateway_authorized
    from .industry_incidents import _frame_audit
    from .industry_video import _bound, _row, models, permission
    from .video_read_boundary import checked
    # Freshness remains mandatory when the camera report was first accepted.
    if (grant.app_id != app['id'] or grant.release_id != app['release_id'] or
            grant.data['source'] != 'camera' or grant.data['metric'] != 'smoke_probability'
            or obs.status != 'processed' or obs.source_id != grant.source_id or obs.entity_id != grant.entity_id
            or obs.data['extractor_id'] != grant.extractor_id or item['verdict'] != 'alarm'
            or item['startup_mode'] != 'automatic' or obs.created_at < grant.enabled_at
            or not grant.enabled_at <= obs.observed_at <= obs.created_at
            or obs.created_at - obs.observed_at > timedelta(seconds=grant.data['max_age_seconds'])):
        return False
    receipts = list(db.scalars(select(Audit).filter_by(workspace_id=p.workspace_id,
                          action=_ACTION, object_id=obs.id).limit(2)))
    if len(receipts) != 1:
        return False
    if 'gateway_marker' in receipts[0].data:
        return gateway_authorized(db, p, app, grant, obs, receipts[0])
    watch = _row(db, p, grant)
    if not (watch and watch.enabled and is_admin(db, p.workspace_id, watch.actor_id)
            and _bound(watch, grant, settings_for(db, app, p.workspace_id), models())):
        return False
    channel = scoped(db, MediaChannel, watch.channel_id, p)
    proof = permission(db, p, app, grant, channel, scoped(db, MediaGateway, channel.gateway_id, p))
    actor = SimpleNamespace(workspace_id=p.workspace_id, user_id=watch.actor_id)
    frame = _frame_audit(db, actor, obs.id, 'industry.video.frame')
    if receipts[0].actor_id != actor.user_id:
        return False
    photo = receipts[0].data
    receipt = checked(scoped(db, VideoReadReservation, frame['receipt'], p))
    request = receipt.data['receipt']['request']
    if (frame['alarm_watch'] != marker(watch, grant) or frame['alarm_grant'] != grant.id
            or frame['watch'] != watch.id or frame['models'] != watch.data['models']
            or frame['endpoint'] != proof['source_key'] or digest(proof) != watch.data['proof']
            or photo['app'] != app['id'] or photo['release'] != app['release_id']
            or photo['input_hash'] != obs.data['input_hash'] or receipt.actor_id != watch.actor_id
            or receipt.channel_id != watch.channel_id or request['mode'] != 'automatic'
            or not receipt.request_key.startswith('watch:') or receipt.data['receipt']['authority'] != proof
            or not authorized_frame(watch,grant,proof,obs.observed_at,receipt,frame)):
        return False
    _photo(db, p, photo['image'], photo['sha'])
    return True


def history(db, p, app, row, identity=None, *, poll=False):
    """Historical frames are display-only and must never enter fusion, decisions, or learning."""
    from .industry_automation import IndustryAlarm, settings_for
    from .industry_observation import _grants, _reading, _valid, _recipients, CHECK_ERRORS
    if (row.workspace_id != p.workspace_id or (row.app_id,row.release_id) != (app['id'],app['release_id'])
            or row.release_id != (app.get('active_release_id') or app['release_id'])):
        return []
    delayed = select(Audit.data['signal_id'].as_string()).where(
        Audit.workspace_id == p.workspace_id, Audit.action == 'industry.alert.delayed', Audit.object_id == row.id)
    query = select(Observation).join(IndustryAlarm, IndustryAlarm.signal_id == Observation.id).where(
        IndustryAlarm.task_id == row.id, IndustryAlarm.workspace_id == p.workspace_id,
        IndustryAlarm.release_id == row.release_id, Observation.workspace_id == p.workspace_id,
        Observation.id.in_(delayed))
    if poll:
        from .fire_poll_area import authorized_history
        query = authorized_history(db,p,row)
        if query is None:
            return []
    if identity:
        query = query.where(Observation.id == identity)
    frames=[]
    for obs in db.scalars(query.order_by(Observation.observed_at.desc()).limit(20)):
        try:
            grant=db.scalar(_grants(p,app).filter_by(source_id=obs.source_id,entity_id=obs.entity_id,
                                                  extractor_id=obs.data['extractor_id'],bound=True))
            if (not grant or not _valid(db,p,grant) or not settings_for(db,app,p.workspace_id).enabled
                    or grant.data['subject'] != row.subject or row.business_key not in _recipients(app,grant.data)):
                continue
            item=_reading(db,p,grant,obs)
            if item and authenticated(db,p,app,grant,obs,item):
                if poll:
                    from .models import now
                    from .fire_poll_area import verified_area
                    if now()-obs.observed_at <= timedelta(seconds=grant.data['max_age_seconds']):
                        continue
                    verified_area(db,row,obs.id)
                frames.append(item)
        except CHECK_ERRORS + (HTTPException,AttributeError,OverflowError):
            continue
    return frames

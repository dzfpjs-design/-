"""Explicit operator referrals from a current, reviewed camera frame."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import UUID, uuid5

from fastapi import HTTPException
from sqlalchemy import select

from . import fire_hints, fire_sampling
from .contracts import digest
from .fire_notice import marker, was_delayed
from .industry_camera import footprint_overlaps
from .industry_camera_reports import _ACTION
from .industry_incidents import _frame_audit, is_smoke
from .industry_observation import _grants, _reading, _recipients, _valid
from .industry_preview import load_app
from .industry_task_models import IndustryIncident, IndustryTaskRequest
from .industry_video import consent_matches
from .models import Observation, VideoReadReservation, now
from .observation_integrity import CHECK_ERRORS
from .services import scoped
from .video_read_boundary import checked

_WINDOW = timedelta(minutes=15)
_CONTEXT_REFRESH_SECONDS = 8
_CONTEXT = {'sensor': {'smoke_concentration', 'smoke_detected', 'fire_weather'},
            'satellite': {'thermal_anomaly'}}
_INVALID = CHECK_ERRORS + (AttributeError, OverflowError)


def _current(db, p, watch, grant, frame, at):
    """An old label, a different watch activation or a replay is never a live referral."""
    if not (grant.enabled_at <= frame.observed <= at
            and at - frame.observed <= min(_WINDOW, timedelta(seconds=grant.data['max_age_seconds']))
            and frame.data.get('report_watch') == marker(watch, grant)
            and fire_sampling.is_admin(db, p.workspace_id, watch.actor_id)
            and not fire_sampling.hide_suggestions(watch, frame.observed)):
        return False
    actor = SimpleNamespace(workspace_id=p.workspace_id, user_id=watch.actor_id)
    source = _frame_audit(db, actor, frame.signal, 'industry.video.frame')
    photo = _frame_audit(db, actor, frame.signal, _ACTION)
    obs = scoped(db, Observation, frame.signal, p)
    if (source['watch'] != watch.id or source['endpoint'] != watch.data['endpoint']
            or source.get('signal_missing') or source.get('view_changed')
            or db.scalar(select(was_delayed(p.workspace_id, frame.signal)))
            or source['models'] != watch.data['models'] or source.get('alarm_watch')
            or photo['app'] != grant.app_id or photo['release'] != grant.release_id
            or photo['image'] != frame.data['photo'] or photo['sha'] != frame.data['sha']
            or photo['input_hash'] != obs.data['input_hash'] or obs.observed_at != frame.observed
            or obs.status != 'processed' or obs.entity_id != grant.entity_id
            or obs.source_id != grant.source_id or obs.data['extractor_id'] != grant.extractor_id
            or obs.data['attributes']['smoke_probability'] != frame.data['features']['smoke_probability']):
        return False
    ticket = checked(scoped(db, VideoReadReservation, source['receipt'], p))
    receipt = ticket.data['receipt']
    request = receipt['request']
    if (ticket.actor_id != watch.actor_id or ticket.channel_id != watch.channel_id
            or ticket.source_key != source['endpoint'] or not ticket.request_key.startswith('watch:')
            or request['mode'] != 'automatic' or not consent_matches(watch, grant, receipt['authority'])
            or not ticket.created_at <= frame.observed < ticket.created_at + timedelta(seconds=request['seconds'])):
        return False
    reading = _reading(db, p, grant, obs, checking=True)
    if reading and reading['metric_ok'] and reading['startup_mode'] == 'automatic':
        return reading
    return None


def _nearby(db, p, grant, frame, at, view):
    # As in the task evidence view, grant creation bounds reception, not instrument time.
    start = max(frame.observed - _WINDOW, at - timedelta(seconds=grant.data['max_age_seconds']))
    obs = db.scalar(select(Observation).filter_by(workspace_id=p.workspace_id,
        entity_id=grant.entity_id, source_id=grant.source_id, status='processed').where(
        Observation.data['extractor_id'].as_string() == grant.extractor_id,
        Observation.created_at >= grant.enabled_at, Observation.observed_at.between(start, at)
    ).order_by(Observation.observed_at.desc(), Observation.id.desc()).limit(1))
    item = _reading(db, p, grant, obs) if obs else None
    if not item:
        return None
    facts = item.get('context') or {}
    if 'radius' in facts and not footprint_overlaps(view, facts, facts['radius']):
        return None
    kind = facts.get('kind', 'sensor')
    level = 'info'
    text = facts.get('text') or item['summary']
    if kind == 'sensor':
        if item['verdict'] == 'unknown':
            return None
        if item['verdict'] == 'alarm':
            level = 'alert'
    elif kind == 'thermal' and facts.get('anomaly'):
        level = 'watch'
        text += '，位置待核对'
    elif kind == 'weather':
        text = text.removeprefix('气象站')
        if facts.get('low_visibility') or facts.get('elevated'):
            level = 'watch'
        if facts.get('low_visibility'):
            text += '。请核对烟感或热红外观测'
    elif kind == 'gap':
        level = 'watch'
    return dict(at=item['observed_at'], kind=kind, text=text, level=level)


def _intersects(grant, view):
    from . import industry_himawari as ahi
    from .fire_hsd import _footprint
    point = ahi.Himawari.model_validate(grant.data['himawari'])
    _, (lat,lon), radius = _footprint(point.latitude,point.longitude)
    return footprint_overlaps(view,dict(lat=lat,lon=lon),radius)


def _satellite_check(db, p, grant, at, expires):
    """Schedule only. A read never starts a download or produces an observation."""
    from . import industry_himawari as ahi
    if not ahi.suitable(db,p,grant.source_id,grant.extractor_id):
        return None
    # Caller has already checked the live binding, object and workflow recipient.
    plan = ahi.status(db,p,grant,True)
    state = plan['state']
    if state not in ('waiting','processed','receiving','pending','retry','solar'):
        return None
    due = datetime.fromisoformat(plan['next_attempt'])
    if state in ('receiving','pending') or due <= at:
        # A worker lease expiry and a queued job are not scheduled scan times.
        return dict(refresh_in=6)
    if due>=expires:
        return None
    hint = dict(refresh_in=min(30,max(2,(due-at).total_seconds()+1)))
    if state in ('waiting','processed'):
        hint['next_attempt'] = due.isoformat()
    return hint


def _related(db, p, app, grant, key, frame, at, expires):
    # An object binding, not a similar name or camera coordinates, bounds this comparison.
    rows, plans = [], []
    can_refresh = False
    for other in db.scalars(_grants(p, app).filter_by(bound=True, entity_id=grant.entity_id)):
        try:
            data = other.data
            if (data['metric'] not in _CONTEXT.get(data['source'], ())
                    or key not in _recipients(app, data) or not _valid(db, p, other)):
                continue
            view = grant.data.get('camera_view')
            automatic = data.get('himawari') and data['metric']=='thermal_anomaly'
            if automatic and not _intersects(other,view):
                continue
            # A new sensor reading can arrive independently of the satellite schedule.
            # This is only a re-read of committed observations for the open photo.
            can_refresh = True
            row = _nearby(db,p,other,frame,at,view)
            if row:
                until = datetime.fromisoformat(row['at']) + timedelta(seconds=data['max_age_seconds'])
                if until > at:
                    rows.append((row, (until - at).total_seconds()))
            if automatic and (not row or row['kind']=='gap'):
                plan = _satellite_check(db,p,other,at,expires)
                if plan:
                    plans.append(plan)
        except _INVALID:
            continue
    priority = {'alert': 2, 'watch': 1, 'info': 0}
    best, valid_for = {}, {}
    for row, ttl in sorted(rows, key=lambda pair: (priority[pair[0]['level']], pair[0]['at']), reverse=True):
        if row['kind'] not in best:
            best[row['kind']] = row
            valid_for[row['kind']] = ttl
    result = dict(related=list(best.values()))
    if valid_for:
        result['related_valid_for'] = valid_for
    if can_refresh:
        result['context_refresh_in'] = min((_CONTEXT_REFRESH_SECONDS, *valid_for.values()))
    if plans and 'thermal' not in best:
        next_attempt = min((datetime.fromisoformat(v['next_attempt']) for v in plans
                            if v.get('next_attempt')),default=None)
        check = dict(refresh_in=min(v['refresh_in'] for v in plans))
        if next_attempt:
            check['next_attempt'] = next_attempt.isoformat()
        result['satellite_check'] = check
    return result


def _request(frame, grant):
    return str(uuid5(UUID(frame.id), 'industry.hint:' + grant.app_id + ':' + grant.id))


def _existing(db, frame, grant):
    identity = _request(frame, grant)
    receipt = db.scalar(select(IndustryTaskRequest).filter_by(workspace_id=frame.workspace_id,
                        app_id=grant.app_id, request_id=identity))
    if not receipt:
        return None
    entry = db.scalar(select(IndustryIncident).filter_by(workspace_id=frame.workspace_id, task_id=receipt.task_id))
    for row in entry.reports if entry else ():
        hint = row.get('hint', {})
        if (row['request_id'] == identity and hint.get('grant_id') == grant.id
                and hint.get('frame_id') == frame.id and hint.get('sha') == frame.data['sha']):
            return dict(task_id=receipt.task_id, linked=row['linked'])
    raise HTTPException(409, '上报记录不完整，请核对警情。')


def context(db, p, app_id, grant_id, frame_id, token=None):
    from .fire_review import _access
    from .industry_tasks import NewIndustryTask, _write
    grant, watch, book = _access(db, p, app_id, grant_id, write=token is not None)
    app = load_app(db, p, app_id)
    frame, _ = fire_hints.load(db, p, watch, grant, frame_id)
    report = _existing(db, frame, grant)
    keys = [key for key in _recipients(app, grant.data) if is_smoke(app, key)]
    at = now()
    try:
        reading = len(keys) == 1 and _current(db, p, watch, grant, frame, at)
    except _INVALID:
        reading = None
    active = bool(reading)
    confirmation = None
    if active and frame.label == 'smoke' and frame.data.get('reviewer') and frame.data.get('label_revision'):
        confirmation = digest([p.workspace_id, p.user_id, app_id, grant.release_id, keys[0], frame.id,
                               frame.data['hint'], frame.version, frame.data['label_revision'], frame.data['reviewer']])
    if token is None:
        ttl = min(grant.data['max_age_seconds'], _WINDOW.total_seconds()) - (at - frame.observed).total_seconds()
        details = (_related(db,p,app,grant,keys[0],frame,at,at+timedelta(seconds=ttl))
                   if active and ttl>0 else dict(related=[]))
        return dict(active=active, expires_in=max(0, ttl) if active else None,
                    confirmation=None if report else confirmation, report=report,
                    **details)
    if token != confirmation or not fire_hints.intact(db, watch, grant, book):
        raise HTTPException(409, '画面已过期或复核结果已变，请重新核对。')
    if report:
        return report
    stamp = frame.observed.astimezone(timezone(timedelta(hours=8))).strftime('%m月%d日 %H:%M:%S')
    body = NewIndustryTask(release_id=grant.release_id, request_id=_request(frame, grant), business_key=keys[0],
                           subject=grant.data['subject'], title='疑似烟雾核查', urgent=True,
                           description=f'值班员复核摄像头画面后上报。拍摄时间 {stamp}（北京时间）。')
    hint = dict(grant_id=grant.id, frame_id=frame.id, sha=frame.data['sha'], version=frame.version)
    result = _write(db, p, app_id, body, hint=hint, camera_reading=reading)
    return dict(task_id=result['id'], linked=bool(result.get('report_added')))


def referral_match(db, p, app, key, reading):
    # A manual decision must not bypass camera track, signal-loss or location conflicts.
    from .industry_incidents import match_alarm, _incident, _view_conflict
    match, _ = match_alarm(db, p, app, key, reading)
    if not match or match[0].release_id != app['release_id'] or _view_conflict(db, p, app, match[0], reading):
        return None
    entry = _incident(db, match[0])
    if entry and any(r.get('hint') and r['hint']['grant_id'] != reading['grant_id'] for r in entry.reports):
        return None
    return match


def describe(db, entry, reports, show_hints):
    from .fire_review import FireFrame
    ids = [r['hint']['frame_id'] for r in entry.reports if r.get('hint')]
    labels = dict(db.execute(select(FireFrame.id, FireFrame.label).filter_by(
                  workspace_id=entry.workspace_id).where(FireFrame.id.in_(ids))).all())
    for row, public in zip(entry.reports, reports):
        if hint := row.get('hint'):
            identity = hint['frame_id']
            if show_hints:
                public['hint_frame'] = identity
            if identity in labels and labels[identity] != 'smoke':
                public['hint_corrected'] = True


def evidence(db, p, task, frame_id):
    from .fire_review import _access
    entry = db.scalar(select(IndustryIncident).filter_by(workspace_id=p.workspace_id, task_id=task.id))
    for row in entry.reports if entry else ():
        hint = row.get('hint', {})
        if hint.get('frame_id') != str(frame_id):
            continue
        grant, watch, _ = _access(db, p, task.app_id, UUID(hint['grant_id']))
        frame, photo = fire_hints.load(db, p, watch, grant, frame_id)
        if (grant.release_id == task.release_id and grant.data['subject'] == task.subject
                and fire_sampling.is_admin(db, p.workspace_id, watch.actor_id)
                and frame.data.get('report_watch') == marker(watch, grant)
                and task.business_key in _recipients(load_app(db, p, task.app_id), grant.data)
                and frame.data['sha'] == hint['sha'] and row['request_id'] == _request(frame, grant)
                and (_existing(db, frame, grant) or {}).get('task_id') == task.id):
            return photo
    raise HTTPException(404, '未找到这条警情的上报画面。')

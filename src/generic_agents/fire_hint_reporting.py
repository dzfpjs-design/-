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
from .industry_incidents import _frame_audit, _uncertain_view, is_smoke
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
    if source.get('alarm_watch'):
        return False
    return original_reading(db, p, watch, grant, frame, actor, source)


def original_reading(db, p, watch, grant, frame, actor, source):
    """Verify a retained camera original. Live referral eligibility still requires _current."""
    photo = _frame_audit(db, actor, frame.signal, _ACTION)
    obs = scoped(db, Observation, frame.signal, p)
    if (source['watch'] != watch.id or source['endpoint'] != watch.data['endpoint']
            or source.get('signal_missing') or _uncertain_view(source)
            or db.scalar(select(was_delayed(p.workspace_id, frame.signal)))
            or source['models'] != watch.data['models']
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
        return dict(reading, referral_view=source.get('referral_view'))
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
    if grant.data.get('himawari'):
        from .industry_himawari import interruption
        gap = interruption(db, grant, obs.id)
        if gap:
            return dict(at=gap['interrupted_at'], kind='gap', level='watch',
                        text=gap['reason'] + '，需补充观测')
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
    if state not in ('waiting','processed','receiving','pending','retry','solar','interrupted'):
        return None
    due = datetime.fromisoformat(plan['next_attempt'])
    if state in ('receiving','pending') or due <= at:
        # A worker lease expiry and a queued job are not scheduled scan times.
        return dict(refresh_in=6)
    if due>=expires:
        return None
    hint = dict(refresh_in=min(30,max(2,(due-at).total_seconds()+1)))
    if state in ('waiting','processed','solar','interrupted'):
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


def _request(frame, grant, slot=0):
    # The first report keeps its original identity, including for older releases.
    name = 'industry.hint:' + grant.app_id + ':' + grant.id
    return str(uuid5(UUID(frame.id), name if not slot else name + ':' + str(slot)))


def _existing(db, frame, grant, slot):
    identity = _request(frame, grant, slot)
    receipt = db.scalar(select(IndustryTaskRequest).filter_by(workspace_id=frame.workspace_id,
                        app_id=grant.app_id, request_id=identity))
    if not receipt:
        return None
    entry = db.scalar(select(IndustryIncident).filter_by(workspace_id=frame.workspace_id, task_id=receipt.task_id))
    for row in entry.reports if entry else ():
        hint = row.get('hint', {})
        if (row['request_id'] == identity and hint.get('grant_id') == grant.id
                and hint.get('frame_id') == frame.id and hint.get('sha') == frame.data['sha']
                and hint.get('slot', 0) == slot):
            return dict(task_id=receipt.task_id, linked=row['linked'], region=hint.get('region'))
    raise HTTPException(409, '上报记录不完整，请核对警情。')


def _reported_areas(db, frame, grant):
    """New case only on explicit confirmation of a clearly separate marked plume."""
    from .fire_watch_focus import compact
    from .smoke_regions import distinct
    reports = []
    while item := _existing(db, frame, grant, len(reports)):
        reports.append(item)
    if not reports:
        return None, [], 0
    area = compact(frame.data.get('region'))
    match = next((r for r in reversed(reports) if not distinct(area, compact(r['region']))), None)
    current = match or reports[-1]
    report = dict(task_id=current['task_id'], linked=current['linked'])
    others = [dict(task_id=r['task_id'], region=r['region']) for r in reports if r is not current]
    return report, others, 0 if match else len(reports)


def duty_review(db, p, app, selected=None):
    """Short list of reportable, repeated sightings. Revalidate on each open and write."""
    from . import fire_hint_pair
    from .fire_review import _access, FireFrame as Frame
    from .industry_observation import IndustryObservationGrant as Grant
    from .industry_video import IndustryVideoWatch as Watch
    from .map_access import require_evidence

    at = now()
    # Only automatic, unassigned originals with a sealed temporal observation
    # qualify. In particular an archived label or an open spot check cannot
    # provide the live photo. The existing evidence boundary checks both.
    query = (select(Frame.id,Grant.id)
        .join_from(Frame,Observation,Observation.id==Frame.signal)
        .join(Grant,(Grant.entity_id==Observation.entity_id)&(Grant.source_id==Observation.source_id)
              &(Grant.extractor_id==Observation.data['extractor_id'].as_string()))
        .join(Watch,Watch.grant_id==Grant.id)
        .where(Frame.workspace_id==p.workspace_id,Observation.workspace_id==p.workspace_id,
               Grant.workspace_id==p.workspace_id,Watch.workspace_id==p.workspace_id,
               Grant.app_id==app['id'],Grant.release_id==app['release_id'],Grant.bound.is_(True),
               Watch.enabled.is_(True),Frame.task_id.is_(None),Observation.status=='processed',
               Frame.observed.between(at-_WINDOW,at),Frame.observed>=Grant.enabled_at,
               Frame.data['hint'].as_string().is_not(None),
               Frame.data['pair_source']['watch'].as_string().is_not(None),
               Frame.data['temporal']['media_interval_us'].as_string().is_not(None)))
    if selected is not None:
        query = query.where(Frame.id==str(selected))
    else:
        query = query.where(Frame.label.is_(None) | (Frame.label=='smoke'))
    query = query.order_by(Frame.label.is_(None),Frame.observed,Frame.id)
    candidates = db.execute(query.execution_options(yield_per=24))
    items, sources, checked_labels = [], {}, {}
    partial = False
    for identity,gid in candidates:
        if not sources:
            require_evidence(db,p,None)
        try:
            if gid not in sources:
                sources[gid] = _access(db,p,app['id'],gid)
            grant,row,book = sources[gid]
            keys = [k for k in _recipients(app,grant.data) if is_smoke(app,k)]
            if len(keys)!=1:
                continue
            frame,_ = fire_hints.load(db,p,row,grant,identity)
            if not _current(db,p,row,grant,frame,at):
                continue
            if frame.label is not None:
                if gid not in checked_labels:
                    checked_labels[gid] = fire_hints.intact(db,row,grant,book)
                if not (checked_labels[gid] and frame.data.get('reviewer') and frame.data.get('label_revision')):
                    partial = True
                    continue
                if selected is None:
                    report,_,additional = _reported_areas(db,frame,grant)
                    if report and not additional:
                        continue
            match = frame.data['temporal']
            item = dict(id=identity,grant_id=gid,subject=grant.data['subject'],at=frame.observed,
                        label=frame.label,hint=True,version=book.version if book else 0)
            if frame.label is None:
                item.update(earlier=match['earlier'],area=match['box'],
                            interval_ms=round(match['media_interval_us']/1000))
                fire_hint_pair.decorate(db,p,row,grant,frame,item)
                if not item.get('review_cue'):
                    continue
            if frame.data.get('region'):
                item['region'] = frame.data['region']
            expires = frame.observed + min(_WINDOW,timedelta(seconds=grant.data['max_age_seconds']))
            item['expires_in'] = (expires-now()).total_seconds()
            if item['expires_in']>0:
                items.append(item)
        except HTTPException as exc:
            if exc.status_code >= 500:
                partial = True
            continue
        except _INVALID:
            partial = True
            continue
        if len(items)==6:
            break
    candidates.close()
    if selected is not None and partial:
        raise HTTPException(503,'暂时无法核对原图和复核结果。')
    if selected is not None and len(items)!=1:
        raise HTTPException(409,'画面已过期或值守授权已变化。')
    return dict(items=items[:5],more=len(items)>5,partial=partial)


def context(db, p, app_id, grant_id, frame_id, token=None):
    from .fire_review import _access
    from .industry_tasks import NewIndustryTask, _write
    grant, watch, book = _access(db, p, app_id, grant_id, write=token is not None)
    app = load_app(db, p, app_id)
    frame, _ = fire_hints.load(db, p, watch, grant, frame_id)
    report, others, slot = _reported_areas(db, frame, grant)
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
                               frame.data['hint'], _snapshot(grant, frame), frame.data['reviewer']])
    if token is None:
        ttl = min(grant.data['max_age_seconds'], _WINDOW.total_seconds()) - (at - frame.observed).total_seconds()
        details = (_related(db,p,app,grant,keys[0],frame,at,at+timedelta(seconds=ttl))
                   if active and ttl>0 else dict(related=[]))
        return dict(active=active, expires_in=max(0, ttl) if active else None,
                    confirmation=None if report and not slot else confirmation, report=report,
                    **(dict(additional=True) if slot and confirmation else {}),
                    **(dict(related_reports=others) if others else {}), **details)
    if token != confirmation or not fire_hints.intact(db, watch, grant, book):
        raise HTTPException(409, '画面已过期或复核结果已变，请重新核对。')
    if report and not slot:
        return report
    stamp = frame.observed.astimezone(timezone(timedelta(hours=8))).strftime('%m月%d日 %H:%M:%S')
    body = NewIndustryTask(release_id=grant.release_id, request_id=_request(frame, grant, slot), business_key=keys[0],
                           subject=grant.data['subject'], title='疑似烟雾核查', urgent=True,
                           description=f'值班员复核摄像头画面后上报。拍摄时间 {stamp}（北京时间）。')
    hint = _snapshot(grant, frame, slot)
    result = _write(db, p, app_id, body, hint=hint, camera_reading=reading)
    return dict(task_id=result['id'], linked=bool(result.get('report_added')))


def _snapshot(grant, frame, slot=0):
    # This is the operator's selection at confirmation, never a model suggestion.
    return dict(grant_id=grant.id, frame_id=frame.id, sha=frame.data['sha'], version=frame.version,
                revision=frame.data['label_revision'], watch=frame.data['report_watch'],
                region=frame.data.get('region'), **(dict(slot=slot) if slot else {}))


def _automatic_area(db, p, sign, watch, grant):
    from .fire_alarm_areas import checked as verified_areas
    signal = sign['signal_id']
    video = _frame_audit(db, p, signal, 'industry.video.frame')
    if (video.get('alarm_watch') != marker(watch, grant) or video.get('category') != 'alert'
            or video.get('picture_issue') or watch.actor_id != p.user_id
            or video.get('referral_view') != watch.data.get('referral_view')):
        return None
    photo = _frame_audit(db, p, signal, _ACTION)
    areas = verified_areas(watch, grant, signal, photo, video)
    return areas[0]['box'] if len(areas) == 1 else None


def compatible(db, p, app, row, sign, incoming):
    """Only veto an existing match. Never assign a task on pixel overlap alone."""
    from .fire_review import FireFrame
    from .fire_watch_focus import compact
    from .industry_incidents import _incident
    from .industry_video import _row
    from .smoke_sequence import _aligned
    entry = _incident(db, row)
    prior = [r['hint'] for r in entry.reports if 'hint' in r] if entry else []
    if not prior:
        return True
    try:
        if row.release_id != app['release_id'] or sign.get('delayed'):
            return False
        grant = db.scalar(_grants(p, app).filter_by(id=sign['grant_id']))
        if not grant or grant.version != sign['grant_version']:
            return False
        watch = _row(db, p, grant)
        if not watch or not watch.enabled or not (view := watch.data.get('referral_view')):
            return False
        if incoming and sign.get('referral_view') != view:
            return False
        area = compact(incoming['region'] if incoming else _automatic_area(db, p, sign, watch, grant))
        if not area:
            return False
        # An intervening relabel, including a correction back to smoke, invalidates
        # the original association. Keep every original rectangle to prevent drift.
        ids = [item['frame_id'] for item in prior]
        frames = {f.id: f for f in db.scalars(select(FireFrame).filter_by(
            workspace_id=p.workspace_id).where(FireFrame.id.in_(ids)))}
        at = now()
        for item in prior:
            frame = frames[item['frame_id']]
            original = compact(item.get('region'))
            if (not original or frame.label != 'smoke' or item != _snapshot(grant, frame, item.get('slot', 0))
                    or not _aligned(original, area, .5)):
                return False
            fire_hints.validate(frame)
            current = _current(db, p, watch, grant, frame, at)
            if not current or current.get('referral_view') != view:
                return False
        return True
    except _INVALID:
        return False


def referral_match(db, p, app, key, reading, hint):
    # A manual decision must not bypass camera track, signal-loss or location conflicts.
    from .industry_incidents import match_alarm, _view_conflict
    if hint.get('slot'):
        return None  # A separate plume in a single exposure has its own acknowledgement.
    match, _ = match_alarm(db, p, app, key, reading, hint=hint)
    if not match or match[0].release_id != app['release_id'] or _view_conflict(db, p, app, match[0], reading):
        return None
    return match


def describe(db, entry, reports, show_hints):
    from .fire_review import FireFrame
    ids = [r['hint']['frame_id'] for r in entry.reports if r.get('hint')]
    from .smoke_sequence import _box
    frames = {f.id: f for f in db.scalars(select(FireFrame).filter_by(
        workspace_id=entry.workspace_id).where(FireFrame.id.in_(ids)))}
    for row, public in zip(entry.reports, reports):
        if hint := row.get('hint'):
            identity = hint['frame_id']
            if show_hints:
                public['hint_frame'] = identity
                if _box(hint.get('region')):
                    public['hint_region'] = hint['region']
                if ('region' in hint and identity in frames
                        and hint['region'] != frames[identity].data.get('region')):
                    public['hint_region_changed'] = True
            if identity in frames and frames[identity].label != 'smoke':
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
        slot = hint.get('slot', 0)
        if (grant.release_id == task.release_id and grant.data['subject'] == task.subject
                and fire_sampling.is_admin(db, p.workspace_id, watch.actor_id)
                and frame.data.get('report_watch') == marker(watch, grant)
                and task.business_key in _recipients(load_app(db, p, task.app_id), grant.data)
                and frame.data['sha'] == hint['sha'] and row['request_id'] == _request(frame, grant, slot)
                and (_existing(db, frame, grant, slot) or {}).get('task_id') == task.id):
            return photo
    raise HTTPException(404, '未找到这条警情的上报画面。')

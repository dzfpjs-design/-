"""Correlate smoke reports and identify overdue human handoffs in the application.

All writers hold the same DomainInstance row lock as task commands. Notices
do not advance the workflow, sign for a person or invalidate their draft.
"""
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy import select

from .industry_preview import load_app
from .industry_task_models import IndustryIncident, IndustryObjectRecord, IndustryTask
from .fire_joint_dispatch import independent
from .fire_area_dispatch import independent_source
from .models import Membership, User, now
from .services import audit

MERGE_WINDOW = timedelta(minutes=15)
VIDEO_GAP = timedelta(seconds=240)
ACK_WINDOW = timedelta(minutes=2)
_LABELS = {'intake': '接警', 'dispatch': '安排核查', 'observe': '核对观测',
           'field': '现场核查', 'collect': '整理证据', 'assess': '综合研判', 'decide': '处置决定'}


def _iso(value):
    return value.astimezone(timezone.utc).isoformat() if value else None


def is_smoke(app, key):
    return (app.get('execution') == 'agents' and key in app.get('coordination', {})
            and any(b['key'] == key and b.get('sheet', {}).get('code') == 'smoke'
                    for b in app['businesses']))


def explicit_roots(db, workspace_id, app_id, task_ids):
    """Take account of origins on later referrals as well as the original sheet."""
    roots = {key: set() for key in task_ids}
    if not roots:
        return roots
    links = {}
    for key, reports in db.execute(select(IndustryIncident.task_id, IndustryIncident.reports).where(
            IndustryIncident.workspace_id == workspace_id, IndustryIncident.task_id.in_(task_ids))):
        links[key] = {r[field] for r in reports for field in ('parent_id', 'object_ref')
                      if r.get(field) and r[field] != key}
    record_ids = set(task_ids).union(*links.values())
    records = db.scalars(select(IndustryObjectRecord).where(
        IndustryObjectRecord.workspace_id == workspace_id, IndustryObjectRecord.app_id == app_id,
        IndustryObjectRecord.task_id.in_(record_ids)))
    by_task = {}
    for record in records:
        by_task[record.task_id] = record.root_id
        if record.task_id in roots and record.origin_id:
            roots[record.task_id].add(record.root_id)
    for key, refs in links.items():
        roots[key].update(by_task.get(ref, ref) for ref in refs)
    return roots


def correlate(db, p, app, key, subject, *, observed_at=None, origin=None):
    """Only an exact object within an open, permitted application lineage."""
    if not is_smoke(app, key):
        return None
    at = now()
    from .fire_notice import live_case
    query = select(IndustryTask).where(live_case(IndustryTask), independent(), independent_source(),
        IndustryTask.workspace_id == p.workspace_id, IndustryTask.app_id == app['id'],
        IndustryTask.business_key == key, IndustryTask.status != 'completed',
        IndustryTask.subject == subject.strip(), IndustryTask.created_at >= at - MERGE_WINDOW)
    if not observed_at:
        # A manual request deliberately names the currently published rules.
        query = query.where(IndustryTask.release_id == app['release_id'])
    if observed_at:
        stamp = datetime.fromisoformat(observed_at)
        query = query.where(IndustryTask.created_at.between(stamp - MERGE_WINDOW, stamp + MERGE_WINDOW))
    rows = list(db.scalars(query.order_by(IndustryTask.created_at.desc(), IndustryTask.id).with_for_update()))
    if origin and rows:
        root = db.scalar(select(IndustryObjectRecord.root_id).where(
            IndustryObjectRecord.workspace_id == p.workspace_id, IndustryObjectRecord.app_id == app['id'],
            IndustryObjectRecord.task_id == str(origin))) or str(origin)
        roots = explicit_roots(db, p.workspace_id, app['id'], [r.id for r in rows])
        # Prefer a positive match over a newer unnamed referral. Different
        # explicit dossiers may share a place name but never share a dispatch.
        rows = sorted((r for r in rows if not roots[r.id] or roots[r.id] == {root}),
                      key=lambda r: not roots[r.id])
    for row in rows:
        # Once the field team has reported all clear, renewed smoke needs
        # a fresh intake/acknowledgement, even while review is still open.
        if any(item.get('findings', {}).get('field') == 'clear'
               or item.get('fire_action') == 'exclude' for item in row.history):
            continue
        pinned = app
        if row.release_id != app['release_id']:
            try:
                pinned = load_app(db, p, app['id'], release_id=row.release_id, for_write=True)
            except HTTPException as exc:
                if exc.status_code == 404:
                    continue
                raise
        if is_smoke(pinned, key):
            return row, pinned
    return None


def _frame_audit(db, p, signal, action):
    from .models import Audit
    rows = list(db.scalars(select(Audit).filter_by(workspace_id=p.workspace_id,
        object_id=signal, action=action).limit(2)))
    if len(rows) != 1 or rows[0].actor_id != p.user_id:
        raise ValueError('ambiguous video provenance')
    return rows[0].data


def _uncertain_view(frame):
    from .fire_visibility import breaks_view
    return breaks_view(frame)


def _live_frame(db, p, watch, grant, signal, proof, first, *, successor=None, historical_anchor=False):
    """Recheck two actual camera reports. A historic receipt never permits another read."""
    from .industry_camera_reports import _ACTION
    from .fire_notice import authorized_frame
    from .industry_observation import _reading
    from .models import Observation, VideoReadReservation
    from .services import scoped
    from .smoke_sequence import _box
    from .video_read_boundary import checked
    obs = scoped(db, Observation, signal, p)
    frame = _frame_audit(db, p, signal, 'industry.video.frame')
    if frame.get('signal_missing') or _uncertain_view(frame):
        return None
    photo = _frame_audit(db, p, signal, _ACTION)
    receipt = checked(scoped(db, VideoReadReservation, frame['receipt'], p))
    request = receipt.data['receipt']['request']
    stamp = obs.observed_at
    box = _box(frame['box'])
    # Only the incoming report is live. A previously accepted receipt must
    # have been current when the next frame was taken. An older segment
    # anchor is geometry only and cannot initiate or refresh a notice.
    as_of = successor if successor is not None else now()
    if (obs.status != 'processed' or obs.data['extractor_id'] != grant.extractor_id
            or obs.entity_id != grant.entity_id or obs.source_id != grant.source_id
            or not grant.enabled_at <= stamp <= as_of
            or (not historical_anchor and as_of - stamp > timedelta(seconds=grant.data['max_age_seconds']))
            or photo['input_hash'] != obs.data['input_hash'] or photo['app'] != grant.app_id
            or photo['release'] != grant.release_id or frame['watch'] != watch.id
            or frame['models'] != watch.data['models'] or frame['endpoint'] != proof['source_key']
            or frame['continuity']['first'] != first or frame['continuity']['version'] != watch.version
            or frame['category'] != 'alert' or not box
            or receipt.actor_id != p.user_id or receipt.channel_id != watch.channel_id
            or receipt.data['receipt']['authority'] != proof or request['mode'] != 'automatic'
            or not receipt.request_key.startswith('watch:')
            or not authorized_frame(watch,grant,proof,stamp,receipt,frame)):
        return None
    item = _reading(db, p, grant, obs)
    if item and item['startup_mode'] == 'automatic' and item['verdict'] == 'alarm':
        return stamp, box, receipt.id, photo['sha'], frame.get('segment_batch')


def _camera_history(db, p, row, sign, *, linked=None):
    """Only observations from this camera can establish its track."""
    from .industry_automation import IndustryAlarm
    from .models import Observation
    return (select(IndustryAlarm.signal_id).join(Observation, Observation.id == IndustryAlarm.signal_id)
            .where(IndustryAlarm.workspace_id == p.workspace_id, IndustryAlarm.release_id == row.release_id,
                   IndustryAlarm.task_id.in_([row.id, linked] if linked else [row.id]),
                   Observation.workspace_id == p.workspace_id,
                   Observation.source_id == sign['source_id'], Observation.entity_id == sign['entity_id'])
            .order_by(Observation.observed_at.desc(), IndustryAlarm.created_at.desc()))


def has_later_alarm(db, p, app, key, sign):
    """Arrival order is not capture order, including across several open cases."""
    from .industry_automation import IndustryAlarm
    from .fire_notice import live_case
    from .models import Observation
    return db.scalar(select(Observation.id)
        .join(IndustryAlarm, IndustryAlarm.signal_id == Observation.id)
        .join(IndustryTask, IndustryAlarm.task_id == IndustryTask.id)
        .where(Observation.workspace_id == p.workspace_id, Observation.source_id == sign['source_id'],
               Observation.entity_id == sign['entity_id'], Observation.observed_at > datetime.fromisoformat(sign['observed_at']),
               IndustryAlarm.workspace_id == p.workspace_id, IndustryAlarm.release_id == app['release_id'],
               IndustryTask.workspace_id == p.workspace_id, IndustryTask.app_id == app['id'],
               IndustryTask.release_id == app['release_id'], IndustryTask.business_key == key,
               IndustryTask.status != 'completed', live_case(IndustryTask)).limit(1)) is not None


def _view_conflict(db, p, app, row, sign):
    """A new camera cannot corroborate a point outside its registered view."""
    from .contracts import digest
    from .industry_camera import coverage, task_point
    from .industry_observation import IndustryObservationGrant as Grant, _grants

    place = task_point(db, p, row)
    if not place:
        return None
    grant = db.scalar(_grants(p, app).where(
        Grant.id == sign['grant_id'], Grant.version == sign['grant_version'],
        Grant.entity_id == sign['entity_id'], Grant.source_id == sign['source_id'],
        Grant.bound.is_(True)))
    if not grant or digest(grant.data) != sign['binding']:
        # A changed binding cannot justify attaching an alert to another case.
        return 'separate'
    state, _ = coverage(grant.data.get('camera_view'), place)
    return {'outside':'outside_view', 'blocked':'blocked_view'}.get(state)


def _other_camera_alarm(db, p, row, sign):
    """An independent camera report is not proof that two fires are the same."""
    from sqlalchemy import and_, func
    from .industry_automation import IndustryAlarm
    from .industry_observation import IndustryObservationGrant as Grant
    from .models import Audit, Observation

    # Keep the source kind at intake. Older receipts predate this field, so
    # consult their exact binding, including withdrawn grants, without reading images.
    return db.scalar(select(IndustryAlarm.id)
        .join(Observation, Observation.id == IndustryAlarm.signal_id)
        .outerjoin(Audit, and_(Audit.workspace_id == p.workspace_id, Audit.object_id == row.id,
                   Audit.action.in_(('industry.alert.created', 'industry.alert.linked')),
                   Audit.data['signal_id'].as_string() == IndustryAlarm.signal_id))
        .outerjoin(Grant, and_(Grant.workspace_id == p.workspace_id, Grant.app_id == row.app_id,
                   Grant.release_id == row.release_id, Grant.entity_id == Observation.entity_id,
                   Grant.source_id == Observation.source_id,
                   Grant.extractor_id == Observation.data['extractor_id'].as_string()))
        .where(IndustryAlarm.workspace_id == p.workspace_id, IndustryAlarm.task_id == row.id,
               IndustryAlarm.release_id == row.release_id, Observation.workspace_id == p.workspace_id,
               Observation.source_id != sign['source_id'],
               func.coalesce(Audit.data['source_kind'].as_string(), Grant.data['source'].as_string()) == 'camera')
        .limit(1)) is not None


def match_alarm(db, p, app, key, sign, *, hint=None):
    match, association = _match_alarm(db, p, app, key, sign)
    if match and sign['source'] == 'camera' and is_smoke(app, key):
        from .fire_hint_reporting import compatible
        if not compatible(db, p, app, match[0], sign, hint):
            return None, 'delayed' if sign.get('delayed') else 'separate'
    request = sign.get('supplement_request')
    if match and request:
        from .contracts import digest
        from .industry_camera import task_point
        row = match[0]
        point = task_point(db,p,row) if row.id==request[0] and row.release_id==app['release_id'] else None
        if not point or request[1]!=digest([row.id,point['revision']]):
            return None, 'delayed' if sign.get('delayed') else 'separate'
    return match, association


def _match_alarm(db, p, app, key, sign):
    """The place name alone cannot resume a broken camera track, even in minute one."""
    if sign.get('signal_missing'):
        return None, 'delayed' if sign.get('delayed') else None
    if _uncertain_view(sign):
        return None, 'delayed' if sign.get('delayed') else 'changed_view'
    if sign.get('delayed'):
        return continuing_video(db, p, app, key, sign), 'delayed'
    match = correlate(db, p, app, key, sign['subject'], observed_at=sign['observed_at'])
    if match:
        # Also guard the reverse order: a loss notice cannot absorb the
        # next sensor report or the first real frame after recovery.
        from .industry_automation import IndustryAlarm
        from .models import Audit
        uncertain = select(Audit.id).join(IndustryAlarm, IndustryAlarm.signal_id == Audit.object_id).where(
            IndustryAlarm.workspace_id == p.workspace_id, IndustryAlarm.task_id == match[0].id,
            Audit.workspace_id == p.workspace_id, Audit.action == 'industry.video.frame',
            Audit.data['signal_missing'].as_boolean().is_(True) |
            Audit.data['view_changed'].as_boolean().is_(True) |
            Audit.data['view_unverified'].as_boolean().is_(True) |
            (Audit.data['picture_issue'].as_string()=='unconfirmed'))
        if db.scalar(uncertain.limit(1)):
            return None, 'separate'
    if sign['source'] != 'camera' or not is_smoke(app, key):
        return match, None
    previous = None
    if match:
        row, _ = match
        if sign['startup_mode'] == 'automatic' and sign['metric'] == 'smoke_probability':
            from .fire_joint_dispatch import groups
            group = groups(db, p.workspace_id, app['id'], [row.id]).get(row.id)
            if group:
                # A human joined two openings. That decision is not evidence
                # that another alarm is the same plume. Prove its own track.
                verified = continuing_video(db, p, app, key, sign, within=match, group=group)
                return (verified, 'continuation') if verified else (None, 'separate')
        previous = db.scalar(_camera_history(db, p, row, sign).limit(1))
        if not previous:
            conflict = _view_conflict(db, p, app, row, sign)
            if conflict:
                return None, conflict
            if not sign.get('supplement_request') and _other_camera_alarm(db, p, row, sign):
                return None, 'other_camera'
    if sign['startup_mode'] != 'automatic' or sign['metric'] != 'smoke_probability':
        return match, None
    if match:
        if previous:
            from .fire_repeat import pending_repeat
            if pending_repeat(db,p,app,row,sign,previous):
                return match, 'same_read'
            from .fire_sparse import pending
            if pending(db,p,app,row,sign,previous):
                return match, 'same_camera_area'
            from .fire_poll_area import pending as pending_poll
            if pending_poll(db,p,app,row,sign,previous):
                return match, 'recurring_camera_area'
        if not previous:
            # Do not reassign another camera's ongoing track to the newest
            # case merely because two dispatches share the same place name.
            from .fire_notice import live_case
            other = db.scalar(select(IndustryTask.id).filter_by(
                workspace_id=p.workspace_id, app_id=app['id'], business_key=key,
                subject=sign['subject'].strip()).where(live_case(IndustryTask), independent_source(), IndustryTask.id != row.id,
                    IndustryTask.created_at >= now()-MERGE_WINDOW).limit(1))
            if other or row.release_id != app['release_id']:
                return None, 'separate'
            try:
                current = _frame_audit(db, p, sign['signal_id'], 'industry.video.frame')
            except ValueError:
                current = {}
            if (current.get('continuity') or {}).get('previous'):
                return None, 'separate'
            # A first supporting camera may join one unambiguous sensor alert.
            return match, None
    verified = continuing_video(db, p, app, key, sign, within=match)
    if verified:
        return verified, 'continuation'
    if previous and _different_picture_region(db, p, previous, sign['signal_id']):
        return None, 'different_region'
    return None, 'separate' if match else None


def _different_picture_region(db, p, previous, current):
    """Distinguish image locations, never infer two physical fires from two boxes."""
    from .fire_alarm_areas import distinct
    from .smoke_sequence import _box
    try:
        a, b = (_frame_audit(db, p, key, 'industry.video.frame') for key in (previous, current))
    except ValueError:
        return False
    return (all(a.get(k) and a[k] == b.get(k) for k in ('watch', 'alarm_watch', 'alarm_grant'))
            and all(frame.get('category') in ('alert', 'broad') and not _uncertain_view(frame)
                    and not frame.get('signal_missing') for frame in (a, b))
            and distinct(_box(a.get('box')), _box(b.get('box'))))


def _on_active_track(db, p, watch, signal, first):
    """A live head may already be ahead of the processor during catch-up."""
    tip = watch.data.get('plume') or {}
    if tip.get('first') != first:
        return False
    cursor = tip.get('last')
    for _ in range(16):
        if not cursor:
            return False
        if cursor == signal:
            return True
        spec = _frame_audit(db, p, cursor, 'industry.video.frame')
        proof = spec['continuity']
        if (spec.get('signal_missing') or _uncertain_view(spec)
                or spec['watch'] != watch.id or proof['version'] != watch.version
                or proof['first'] != first):
            return False
        cursor = proof['previous']
    return False


def continuing_video(db, p, app, key, sign, *, within=None, group=None):
    """Extend an existing dispatch only along an uninterrupted, audited camera track."""
    from .contracts import digest
    from .industry_automation import IndustryAlarm, settings_for
    from .industry_observation import CHECK_ERRORS, _grants
    from .industry_video import IndustryVideoWatch, _bound, eligible, models, permission
    from .models import MediaChannel, MediaGateway
    from .services import scoped
    from .smoke_sequence import _aligned
    if (sign['source'] != 'camera' or sign['startup_mode'] != 'automatic'
            or sign['metric'] != 'smoke_probability' or not is_smoke(app, key)):
        return None
    # Never jump over a newer (even completed) case to find an older match.
    from .fire_notice import live_case
    delayed = bool(sign.get('delayed'))
    live = live_case(IndustryTask)
    latest = db.execute(select(IndustryTask, independent()).where(
        IndustryTask.workspace_id == p.workspace_id, IndustryTask.app_id == app['id'],
        IndustryTask.business_key == key, IndustryTask.subject == sign['subject'].strip(),
        ~live if delayed else live, independent_source()).order_by(
        IndustryTask.created_at.desc(), IndustryTask.id).limit(1).with_for_update()).first()
    if not latest:
        return None
    row, separate = latest
    linked = None
    if group:
        if (separate or delayed or not within or row.id != group.secondary_id
                or group.primary_id != within[0].id or group.release_id != app['release_id']
                or row.status != 'pending' or row.history or row.accepted_by):
            return None
        linked, row = row.id, within[0]
    elif not separate:
        return None
    if ((within and row.id != within[0].id)
            or (not delayed and not within and row.created_at >= now()-MERGE_WINDOW) or row.release_id != app['release_id']
            or (delayed and (row.status != 'pending' or row.history or row.accepted_by))
            or row.status not in ('pending', 'in_progress') or (not within and row.created_by != p.user_id)
            or any(item.get('findings', {}).get('field') == 'clear'
                   or item.get('fire_action') == 'exclude' for item in row.history)):
        return None
    incident = _incident(db, row)
    if not within and incident and incident.reports:
        return None
    try:
        signal = sign['signal_id']
        frame = _frame_audit(db, p, signal, 'industry.video.frame')
        track = frame['continuity']
        if not track or not track['previous']:
            return None
        previous, first = track['previous'], track['first']
        history = _camera_history(db, p, row, sign, linked=linked)
        if db.scalar(history.limit(1)) != previous or not first:
            return None
        origin_here = db.scalar(history.where(IndustryAlarm.signal_id == first).limit(1)) == first
        if linked and not origin_here:
            return None
        if delayed:
            # Combine only adjacent, authenticated frames of the very same
            # unacknowledged historical track. Never borrow a live dispatch.
            from .fire_notice import history as delayed_frames
            if not origin_here or not delayed_frames(db,p,app,row,previous):
                return None
        if not within or not origin_here:
            creation = _frame_audit(db, p, row.id, 'industry.alert.created')
            if creation['app_id'] != app['id']:
                return None
        if not origin_here:
            # An exclusion or a bad earlier receipt can split a physical
            # track. Anchor this segment to its own audited opening frame.
            anchor = creation['signal_id']
            if db.scalar(history.where(IndustryAlarm.signal_id == anchor).limit(1)) != anchor:
                return None
        elif not within and creation['signal_id'] != first:
            # Another source may have opened the case. A linked camera track
            # needs its own audited origin, not just a matching subject.
            from .models import Audit
            links = db.scalars(select(Audit).filter_by(workspace_id=p.workspace_id,
                object_id=row.id, action='industry.alert.linked',actor_id=p.user_id)
                .where(Audit.data['signal_id'].as_string() == first).limit(2)).all()
            if len(links) != 1 or links[0].data.get('app_id') != app['id']:
                return None
        if sign['signal_id'] in (first,previous):
            return None
        grant = db.scalar(_grants(p, app).filter_by(id=sign['grant_id']))
        watch = scoped(db, IndustryVideoWatch, frame['watch'], p)
        if (not grant or grant.version != sign['grant_version'] or not watch.enabled
                or watch.actor_id != p.user_id or watch.grant_id != grant.id
                or not _on_active_track(db, p, watch, signal, first)
                or not _bound(watch, grant, settings_for(db, app, p.workspace_id), models())
                or not eligible(db, p, app, grant)):
            return None
        channel = scoped(db, MediaChannel, watch.channel_id, p)
        proof = permission(db, p, app, grant, channel, scoped(db, MediaGateway, channel.gateway_id, p))
        if digest(proof) != watch.data['proof']:
            return None
        b = _live_frame(db, p, watch, grant, signal, proof, first,
                        successor=datetime.fromisoformat(sign['observed_at']) if delayed else None)
        if not b:
            return None
        a = _live_frame(db, p, watch, grant, previous, proof, first, successor=b[0])
        if not origin_here and anchor != previous:
            start = _live_frame(db, p, watch, grant, anchor, proof, first, historical_anchor=True)
            if not (start and a and start[0] < a[0] and _aligned(start[1], b[1], .5)):
                return None
        if (a and timedelta(0) < b[0]-a[0] <= VIDEO_GAP and _aligned(a[1], b[1], .5)
                and a[3] != b[3] and (a[2] != b[2] or
                    (a[4] is not None and b[4] is not None and a[4] < b[4]))):
            return row, app
    except CHECK_ERRORS + (OverflowError, AttributeError):
        # Missing, legacy, revoked or malformed continuity evidence always splits.
        return None
    return None


def _incident(db, row):
    return db.scalar(select(IndustryIncident).where(
        IndustryIncident.workspace_id == row.workspace_id, IndustryIncident.task_id == row.id))


def _record(db, row):
    entry = _incident(db, row)
    if not entry:
        entry = IndustryIncident(workspace_id=row.workspace_id, task_id=row.id, reports=[], escalations={})
        db.add(entry)
        db.flush()
    return entry


def record_report(db, p, row, body, *, linked, hint=None, area=None):
    entry = _record(db, row)
    # Keep every referral on its own report without replacing the original
    # incident's dossier. Source identifiers never enter the public projection.
    origins = {key: str(value) for key, value in (('parent_id', body.parent_id),
               ('object_ref', body.object_ref)) if value}
    if hint:
        origins['hint'] = hint
    if area:
        origins['area_origin'] = area
    entry.reports = [*entry.reports, dict(at=_iso(now()), actor_id=p.user_id,
                    title=body.title.strip(), note=body.description.strip(),
                    linked=linked, request_id=str(body.request_id), **origins)]
    row.urgent = True


def linked_report(db, row, request_id):
    entry = _incident(db, row)
    return bool(entry and any(r['request_id'] == request_id and r['linked'] for r in entry.reports))


def _visible(reports):
    return [{k: report[k] for k in ('title', 'note', 'at')} for report in reports]


def reports_for(db, row):
    entry = _incident(db, row)
    return _project_reports(db, entry, False)


def _project_reports(db, entry, show_hints):
    reports = _visible(entry.reports) if entry else []
    if entry and any(r.get('hint') for r in entry.reports):
        from .fire_hint_reporting import describe
        describe(db, entry, reports, show_hints)
    return reports


def _started(row):
    return datetime.fromisoformat(row.history[-1]['completed_at']) if row.history else row.created_at


def _waiting(app, row):
    if row.status != 'pending' or not is_smoke(app, row.business_key):
        return False
    return app['coordination'][row.business_key].get(row.current_step_id) in ('intake','dispatch','field','decide')


def _split_events(db, workspace, app_id, ids):
    """Fetch all restoration rounds in one query, including same-clock retries."""
    from .models import Audit

    if not ids:
        return {}
    events = {}
    query = select(Audit.object_id, Audit.data['release_id'].as_string(),
                   Audit.data['version'].as_integer(), Audit.created_at).where(
        Audit.workspace_id == workspace, Audit.action == 'industry.fire.split',
        Audit.data['app_id'].as_string() == app_id, Audit.object_id.in_(ids))
    for task, release, version, at in db.execute(query):
        if version is not None:
            events.setdefault((task, release), []).append((version, at))
    for history in events.values():
        history.sort()
    return events


def _restore_rounds(row, events):
    return [item for item in events.get((row.id, row.release_id), ()) if item[0] <= row.version]


def _notice_key(row, restored=None):
    # Use the version recorded by the split, never a subsequent draft or handover version.
    if restored:
        return f'split/{restored[0]}/{row.current_step_id}'
    # A field recheck is a new handoff. Keep all earlier escalation receipts.
    count = sum(h.get('fire_action') == 'recheck' for h in row.history)
    return f'{count}/{row.current_step_id}' if count else row.current_step_id


def escalate(db, p, app):
    """Deliver one in-app escalation per overdue handoff, including old releases."""
    at = now()
    due = select(IndustryTask, IndustryIncident).outerjoin(IndustryIncident,
        (IndustryIncident.task_id == IndustryTask.id) & (IndustryIncident.workspace_id == p.workspace_id)
    ).where(IndustryTask.workspace_id == p.workspace_id, IndustryTask.app_id == app['id'],
            independent(), IndustryTask.status == 'pending', IndustryTask.urgent.is_(True),
            IndustryTask.created_at <= at - ACK_WINDOW)
    versions = {app['release_id']: app}
    recipients = None
    sent = False
    candidates = db.execute(due).all()
    splits = _split_events(db, p.workspace_id, app['id'],
                           [row.id for row, _ in candidates if not row.history and row.version > 1])
    for row, entry in candidates:
        step = row.current_step_id
        rounds = _restore_rounds(row, splits)
        restored = rounds[-1] if rounds else None
        key = _notice_key(row, restored)
        if (entry and key in entry.escalations) or at < _started(row) + ACK_WINDOW:
            continue
        if row.release_id not in versions:
            versions[row.release_id] = load_app(db, p, app['id'], release_id=row.release_id)
        pinned = versions[row.release_id]
        if not _waiting(pinned, row):
            continue
        if recipients is None:
            recipients = list(db.scalars(select(User.id).join(Membership, User.id == Membership.user_id)
                .where(Membership.workspace_id == p.workspace_id, User.active.is_(True),
                       Membership.role == 'admin').order_by(User.id)))
        if not recipients:
            continue
        record = entry or _record(db, row)
        record.escalations = {**record.escalations, key: dict(at=_iso(at), recipients=recipients, step=step)}
        audit(db, p, 'industry.alert.escalated', row.id, dict(
            app_id=row.app_id, release_id=row.release_id, step_id=step, recipients=recipients,
            due_at=_iso(_started(row)+ACK_WINDOW), delivered_at=_iso(at),
            **({'split_version': restored[0]} if restored else {})))
        sent = True
    return sent


def alert_details(db, workspace, app_id, ids):
    """Fetch the same incident and receipt history for one task or a whole page."""
    from .industry_alert_display import first_displays

    if not ids:
        return {}, {}, {}
    entries = {item.task_id: item for item in db.scalars(select(IndustryIncident).where(
        IndustryIncident.workspace_id == workspace, IndustryIncident.task_id.in_(ids)
    ))}
    return entries, first_displays(db, workspace, app_id, ids), _split_events(db, workspace, app_id, ids)


def alert_view(db, app, row, step, *, detail=True, entry=None, notices=None, show_hints=False, splits=None):
    if not is_smoke(app, row.business_key):
        return None
    stages = app['coordination'][row.business_key]
    stage = stages.get(row.current_step_id, 'archived')
    started = _started(row)
    waiting = _waiting(app, row)
    if detail:
        if notices is None:
            notices = alert_details(db, row.workspace_id, row.app_id, [row.id])
        entries, displays, splits = notices
        entry = entries.get(row.id)
    rounds = _restore_rounds(row, splits or {})
    restored = rounds[-1] if rounds and stage == 'intake' and not row.history else None
    notices = entry.escalations if entry else {}
    notice = notices.get(_notice_key(row, restored), {})
    history = {stages.get(r['step_id']): r for r in row.history}
    result = dict(stage=stage, role=step['role'] if step else '', waiting=waiting,
        started_at=_iso(started), deadline_at=_iso(started+ACK_WINDOW) if waiting else None,
        escalated=bool(notice), escalated_at=notice.get('at'), recipient_count=len(notice.get('recipients', [])),
        escalated_to='工作区管理员' if notice else None, acknowledged_at=_iso(row.accepted_at),
        reported_at=_iso(row.created_at),
        received_at=history.get('intake', {}).get('accepted_at') or
            (_iso(row.accepted_at) if stage == 'intake' else None),
        dispatched_at=history.get('dispatch', {}).get('completed_at'),
        field_at=history.get('field', {}).get('completed_at'), reports=[], timeline=[])
    if restored:
        result.update(restored_at=_iso(restored[1]), split_version=restored[0])
    if not detail:
        return result
    result['reports'] = _project_reports(db, entry, show_hints)
    events = [dict(label='警报登记', at=result['reported_at'], role='')]
    events.extend(dict(label='恢复独立处置', at=_iso(at), role='') for _, at in rounds)
    first = displays.get(row.id, {})
    for viewer, label in (('assigned', '值班页面首次显示'), ('admin', '管理页面首次显示')):
        if viewer in first:
            events.append(dict(label=label, at=_iso(first[viewer]), role=''))
    for item in row.history:
        label = _LABELS[stages[item['step_id']]]
        if item.get('accepted_at') and not item.get('agent'):
            events.append(dict(label=label+'签收', at=item['accepted_at'], role=item['role']))
        event = {'recheck':'发起现场复查', 'respond':'转交应急处置', 'finish':'处置完成',
                 'exclude':'复核排除'}.get(item.get('fire_action'), label+'完成')
        events.append(dict(label=event, at=item['completed_at'], role=item['role']))
    if row.accepted_at:
        events.append(dict(label=_LABELS[stage]+'签收', at=_iso(row.accepted_at), role=step['role']))
    for key, notice in notices.items():
        events.append(dict(label=_LABELS[stages[notice.get('step', key)]]+'超时升级', role='工作区管理员', at=notice['at']))
    result['timeline'] = sorted(events, key=lambda e: datetime.fromisoformat(e['at']))
    return result


def pending_alerts(db, p, app, responsible, offset=0):
    """Read-only delivery. It never consumes a notice or takes over a task."""
    versions = {app['release_id']: app}
    candidates = db.execute(select(IndustryTask, IndustryIncident).outerjoin(IndustryIncident,
        (IndustryIncident.task_id == IndustryTask.id) & (IndustryIncident.workspace_id == p.workspace_id)
    ).where(IndustryTask.workspace_id == p.workspace_id, IndustryTask.app_id == app['id'],
            independent(), IndustryTask.status == 'pending', IndustryTask.urgent.is_(True))).all()
    splits = _split_events(db, p.workspace_id, app['id'],
                           [row.id for row, _ in candidates if not row.history and row.version > 1])
    items = []
    for row, entry in candidates:
        if row.release_id not in versions:
            try:
                versions[row.release_id] = load_app(db, p, app['id'], release_id=row.release_id)
            except HTTPException as exc:
                if exc.status_code != 404:
                    raise
                versions[row.release_id] = None
        pinned = versions[row.release_id]
        if not pinned or not _waiting(pinned, row):
            continue
        business = next(b for b in pinned['businesses'] if b['key'] == row.business_key)
        step = next(s for s in business['steps'] if s['id'] == row.current_step_id)
        can_handle = responsible(pinned, step)['user_id'] == p.user_id
        if not can_handle and p.role != 'admin':
            continue
        items.append(dict(id=row.id, title=row.title, subject=row.subject, version=row.version,
            current_step_name=step['name'], can_handle=can_handle,
            alert=alert_view(db, pinned, row, step, detail=False, entry=entry, splits=splits)))
    items.sort(key=lambda item: (not item['alert']['escalated'], item['alert']['started_at'], item['id']))
    # Oldest outstanding handoffs lead the queue. A fresh alarm must also
    # reach a duty officer who is looking at another page or writing a report.
    recent = max(items, key=lambda item: (item['alert']['escalated_at'] or item['alert'].get('restored_at') or
                 item['alert']['started_at'], item['id']), default=None)
    start = min(offset // 20, max(len(items)-1, 0) // 20) * 20
    feed = dict(items=items[start:start+20], total=len(items), offset=start, recent=recent,
                more=start + 20 < len(items), has_escalated=bool(items and items[0]['alert']['escalated']))
    return feed, items

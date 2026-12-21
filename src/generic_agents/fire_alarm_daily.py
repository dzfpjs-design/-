"""On-demand daily reconciliation of archived camera alarms and first duty displays."""
from datetime import date, timedelta, timezone
from types import SimpleNamespace

from fastapi import HTTPException
from sqlalchemy import Date, cast, func, literal, select, tuple_
from sqlalchemy.orm import aliased

from .fire_notice import marker
from .fire_review import FireFrame, _closed
from .industry_alert_display import first_displays
from .industry_automation import IndustryAlarm
from .industry_camera_reports import _ACTION as PHOTO
from .industry_task_models import IndustryTask
from .models import Audit, Evidence, Observation, VideoReadReservation, now

_ZONE = timezone(timedelta(hours=8))
_OPEN = 'industry.alert.created'
_LINK = 'industry.alert.linked'


def _authorizations(db, grant, watch):
    """Recreate each eligible activation, never accept an arbitrary watch marker."""
    result = {(watch.actor_id, marker(watch, grant))}
    starts = select(Audit.actor_id, Audit.data).where(
        Audit.workspace_id == watch.workspace_id, Audit.object_id == watch.id,
        Audit.action == 'industry.video.start', Audit.data['channel'].as_string() == watch.channel_id,
        Audit.data['grant'].as_string() == grant.id,
        Audit.data['consent'].as_string() == watch.data['monitoring_consent'])
    for actor, details in db.execute(starts):
        activation = details.get('revision')
        if type(activation) is int and 0 < activation < watch.data['activation']:
            prior = SimpleNamespace(workspace_id=watch.workspace_id, id=watch.id, actor_id=actor,
                                    channel_id=watch.channel_id, data={**watch.data, 'activation': activation})
            result.add((actor, marker(prior, grant)))
    return sorted(result)


def _alarms(p, grant, watch, authorized):
    # Rank *before* restricting to primary alarms or a day. Supplementary
    # pictures still occupy positions in the original two review queues.
    f, a, t, o = FireFrame, IndustryAlarm, IndustryTask, Observation
    position = func.row_number().over(partition_by=f.label.is_(None), order_by=(f.observed.desc(), f.id)) - 1
    primary = (f.task_id.is_(None) & (a.task_id == t.id) & (o.observed_at == f.observed)
               & (o.data['extractor_id'].as_string() == grant.extractor_id))
    ranked = _closed(p, grant, watch).with_only_columns(
        f.id, f.label, f.signal, position.label('position'), primary.label('primary_alarm'),
        a.created_at.label('at'), a.task_id, o.data['input_hash'].as_string().label('input_hash'),
        f.data['photo'].as_string().label('image'), f.data['sha'].as_string().label('sha')).subquery()
    q = ranked.c
    source, photo, ticket = aliased(Audit), aliased(Audit), VideoReadReservation
    workspace = p.workspace_id
    day = cast(func.timezone('Asia/Shanghai', q.at), Date)
    # Require the original worker photo, camera observation, and read ticket.
    # Authenticated pixels themselves are opened through the existing review route.
    records = (select(q.id, q.label, q.position, q.signal, q.task_id, q.at, day.label('day'),
                      func.count().over(partition_by=q.id).label('copies'))
        .select_from(ranked)
        .join(source, source.object_id == q.signal)
        .join(photo, photo.object_id == q.signal)
        .join(ticket, ticket.id == source.data['receipt'].as_string())
        .join(Evidence, Evidence.id == q.image)
        .where(q.primary_alarm, source.workspace_id == workspace, source.action == 'industry.video.frame',
               source.data['watch'].as_string() == watch.id,
               source.data['endpoint'].as_string() == watch.data['endpoint'],
               source.data['alarm_grant'].as_string() == grant.id,
               tuple_(source.actor_id, source.data['alarm_watch'].as_string()).in_(authorized),
               source.data['supplement_task'].as_string().is_(None),
               ticket.workspace_id == workspace, ticket.channel_id == watch.channel_id,
               ticket.actor_id == source.actor_id, ticket.source_key == watch.data['endpoint'],
               ticket.request_key.startswith('watch:'),
               ticket.data['receipt']['request']['mode'].as_string() == 'automatic',
               photo.workspace_id == workspace, photo.actor_id == source.actor_id, photo.action == PHOTO,
               photo.data['image'].as_string() == q.image, photo.data['sha'].as_string() == q.sha,
               photo.data['app'].as_string() == grant.app_id, photo.data['release'].as_string() == grant.release_id,
               photo.data['input_hash'].as_string() == q.input_hash,
               Evidence.workspace_id == workspace, Evidence.sha256 == q.sha,
               Evidence.media_type.in_(('image/jpeg','image/png'))).subquery())
    return select(records).where(records.c.copies == 1).cte('eligible_alarms')


def _read(db, p, grant, watch, requested):
    alarms = _alarms(p, grant, watch, _authorizations(db, grant, watch))
    r = alarms.c
    target = literal(requested, Date) if requested else func.coalesce(
        select(func.max(r.day)).scalar_subquery(), now().astimezone(_ZONE).date())
    current = select(target.label('day')).cte('selected_day')
    day = current.c.day
    previous = select(func.max(r.day)).where(r.day < day).correlate(current).scalar_subquery()
    following = select(func.min(r.day)).where(r.day > day).correlate(current).scalar_subquery()
    # A missing or contradictory audit is unknown, never an inferred merge.
    events = (select(day, previous.label('previous'), following.label('following'),
                     r.id, r.label, r.position, r.task_id, r.at, Audit.action)
        .select_from(current).outerjoin(alarms, r.day == day)
        .outerjoin(Audit, (Audit.workspace_id == p.workspace_id) & (Audit.object_id == r.task_id)
                   & Audit.action.in_((_OPEN, _LINK)) & (Audit.data['app_id'].as_string() == grant.app_id)
                   & (Audit.data['signal_id'].as_string() == r.signal)
                   & (Audit.data['source_kind'].as_string() == 'camera'))
        .order_by(r.at.desc(), r.id))
    entries = {}
    for record in db.execute(events):
        if record.id is not None:
            opening = None if record.id in entries else {_OPEN: True, _LINK: False}.get(record.action)
            entries[record.id] = (record, opening)
    return record.day, record.previous, record.following, entries


def daily(db, p, grant, watch, day, category, offset):
    try:
        requested = date.fromisoformat(day) if day else None
    except ValueError as exc:
        raise HTTPException(422, '请选择有效的日期。') from exc
    selected, previous, following, entries = _read(db, p, grant, watch, requested)
    tasks = [record.task_id for record, opening in entries.values() if opening]
    views = first_displays(db, p.workspace_id, grant.app_id, tasks)
    counts = dict(all=len(entries), opening=0, merged=0, unknown=0, pending=0,
                  clear=0, smoke=0, uncertain=0, unseen=0)
    page, total = [], 0
    for record, opening in entries.values():
        receipts = views.get(record.task_id, {}) if opening else {}
        role = 'unknown' if opening is None else 'opening' if opening else 'merged'
        outcome = record.label or 'pending'
        counts[role] += 1
        counts[outcome] += 1
        unseen = opening and 'assigned' not in receipts
        if unseen:
            counts['unseen'] += 1
        if category not in ('all', role, outcome) and not (category == 'unseen' and unseen):
            continue
        if offset <= total < offset + 20:
            page.append(dict(id=record.id, at=record.at, opening=opening, label=record.label,
                             assigned_at=receipts.get('assigned'), admin_at=receipts.get('admin'),
                             position=record.position))
        total += 1
    return dict(day=selected, previous=previous, next=following, counts=counts,
                total=total, offset=offset, items=page)

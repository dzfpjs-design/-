"""Read-only alarm photos and separate, task-scoped operator impressions."""
from typing import Literal
from uuid import UUID

from fastapi import HTTPException, Response
from pydantic import Field
from sqlalchemy import func, select

from .contracts import Contract, digest
from .fire_notice import authenticated, authorized_frame, was_delayed
from .fire_onset import BYTE_LIMIT, LIMIT, FireWindow, _verify_images, _window_binding
from .fire_review import FireFrame, _scope
from .fire_sampling import is_admin
from .industry_automation import IndustryAlarm, settings_for
from .industry_camera_reports import references
from .industry_incidents import is_smoke
from .industry_observation import _excluded, _grants
from . import industry_video
from .industry_video import _bound, _row, consent_matches, eligible, permission
from .models import Audit, Evidence, MediaChannel, MediaGateway, Observation, VideoReadReservation, now
from .observation_integrity import CHECK_ERRORS
from .services import audit, scoped
from .video_read_boundary import checked

_INVALID = CHECK_ERRORS + (AttributeError, OverflowError)
_FLAGS = ('signal_missing', 'view_changed', 'picture_issue', 'review_only', 'supplement',
          'supplement_task', 'delayed', 'gateway_upload', 'gateway_marker')
_NOTE = 'industry.camera.before.impression'


class Impression(Contract):
    request_id: UUID
    version: int = Field(strict=True, ge=0)
    index: int = Field(strict=True, ge=0, lt=LIMIT)
    note: Literal['smoke', 'cloud', 'landmark', 'uncertain'] | None
    place: str | None = Field(default=None, strict=True, pattern=r'^[0-9a-f]{64}$')


def _allowed(p, app, task):
    from .industry_tasks import _current
    return (task.workspace_id == p.workspace_id and task.app_id == app['id']
            and task.release_id == app['release_id'] == (app.get('active_release_id') or app['release_id'])
            and task.urgent and task.status in ('pending', 'in_progress') and is_smoke(app, task.business_key)
            and (p.role == 'admin' or (p.role == 'operator' and _current(app, task)[2]['user_id'] == p.user_id)))


def _current_capture(db, p, app, reading, photo, entry, frame, obs, size):
    """Check provenance without fetching either image payload on the task page."""
    grant = db.scalar(_grants(p, app).filter_by(id=reading['grant_id'], bound=True))
    if not grant or grant.version != reading['grant_version'] or not eligible(db, p, app, grant):
        return
    watch = _row(db, p, grant)
    if not (watch and watch.enabled and watch.id == entry.watch_id and watch.data.get('activation')
            and all(watch.data.get(k) is True for k in ('continuous', 'retain_before', 'duty_before'))
            and _scope(watch) == entry.scope == frame.scope and is_admin(db, p.workspace_id, watch.actor_id)
            and _bound(watch, grant, settings_for(db, app, p.workspace_id), industry_video.models())):
        return
    channel = scoped(db, MediaChannel, watch.channel_id, p)
    proof = permission(db, p, app, grant, channel, scoped(db, MediaGateway, channel.gateway_id, p))
    if digest(proof) != watch.data['proof'] or not consent_matches(watch, grant, proof):
        return
    info, log, receipt = _window_binding(db, watch, grant, entry, frame, obs)
    if (info.get('duty_before') is not True or any(log.get(k) for k in _FLAGS)
            or not 0 < len(info['frames']) <= LIMIT or not 0 < size <= BYTE_LIMIT
            or size != sum(f['size'] for f in info['frames'])
            or receipt['image'] != photo['image'] or receipt['sha'] != photo['sha']
            or log['alarm_grant'] != grant.id or log['watch'] != watch.id
            or log['models'] != watch.data['models'] or log['endpoint'] != proof['source_key']):
        return
    image = scoped(db, Evidence, photo['image'], p)
    if (image.sha256 != photo['sha'] or image.size_bytes != info['alarm']['size']
            or image.media_type != 'image/jpeg' or image.data.get('modality') != 'image' or _excluded(image.data)):
        return
    ticket = checked(scoped(db, VideoReadReservation, log['receipt'], p))
    if (ticket.actor_id == watch.actor_id and ticket.channel_id == watch.channel_id
            and ticket.request_key.startswith('watch:') and ticket.data['receipt']['authority'] == proof
            and ticket.data['receipt']['request']['mode'] == 'automatic'
            and authorized_frame(watch, grant, proof, obs.observed_at, ticket, log)):
        return grant


def _sequences(db, p, app, task, readings, photos, signals, *, lock=False):
    selected = {}
    for r in readings:
        key = r['observation_id']
        if (key in signals and key in photos and r['source'] == 'camera' and r['verdict'] == 'alarm'
                and r['startup_mode'] == 'automatic' and r.get('coverage') not in ('outside', 'blocked')
                and not any(r.get(k) or photos[key].get(k) for k in _FLAGS)):
            selected[key] = r
    if not selected:
        return
    # Restrict by the actual task alarm even on direct requests with a guessed signal.
    q = (select(FireWindow, FireFrame, Observation, func.octet_length(FireWindow.images))
         .join(FireFrame, FireFrame.signal == FireWindow.signal)
         .join(Observation, Observation.id == FireWindow.signal)
         .join(IndustryAlarm, IndustryAlarm.signal_id == FireWindow.signal)
         .where(FireWindow.signal.in_(selected.keys()), FireWindow.expires_at > now(),
                FireWindow.workspace_id == p.workspace_id, FireFrame.workspace_id == p.workspace_id,
                Observation.workspace_id == p.workspace_id, IndustryAlarm.workspace_id == p.workspace_id,
                IndustryAlarm.release_id == task.release_id, IndustryAlarm.task_id == task.id,
                FireFrame.task_id.is_(None), ~was_delayed(p.workspace_id, FireWindow.signal)))
    if lock:
        # A watch can be stopped without taking the app lock. Lock its current
        # source in reader order, then re-evaluate the window and its expiry.
        from .fire_camera_pairs import _lock_source
        source = db.execute(q.with_only_columns(FireWindow.signal,FireWindow.watch_id)).one_or_none()
        if not source:
            return
        try:
            _lock_source(db,p,dict(alarm_grant=selected[source.signal]['grant_id'],watch=source.watch_id))
        except HTTPException as exc:
            if exc.status_code not in (403,404,409):
                raise
            return
        q = q.with_for_update(of=FireWindow).execution_options(populate_existing=True)
    for entry, frame, obs, size in db.execute(q):
        reading = selected[entry.signal]
        try:
            grant = _current_capture(db, p, app, reading, photos[entry.signal], entry, frame, obs, size)
        except _INVALID:
            continue
        if grant and entry.expires_at > now():
            yield entry, grant, obs, reading


def attach(db, p, app, task, items, readings, photos, alarm_ids):
    """Decorate display items only, leaving the signed decision basis intact."""
    if not photos or not alarm_ids or not _allowed(p, app, task):
        return
    by_signal = {item['frame']: item for item in items if item.get('frame') and item.get('triggered')}
    for entry, _, _, _ in _sequences(db, p, app, task, readings, photos, alarm_ids & by_signal.keys()):
        info = entry.data['info']
        by_signal[entry.signal]['before_alarm'] = dict(alarm_at=info['alarm']['at'], frames=[
            dict(index=i, at=f['at']) for i, f in enumerate(info['frames'])])


def _verified(db, p, app, task, signal, *, lock=False):
    from .industry_incident_evidence import _check
    if _allowed(p, app, task):
        _, readings, changed = _check(db, p, app, task)
        if not changed:
            current = [r for r in readings if r['observation_id'] == signal]
            photos = references(db, p, task, current)
            for entry, grant, obs, reading in _sequences(db, p, app, task, current, photos, {signal}, lock=lock):
                try:
                    if not authenticated(db, p, app, grant, obs, reading):
                        break
                    parts = _verify_images(entry)
                except _INVALID:
                    break
                if entry.expires_at > now():
                    return entry, parts, reading, photos[signal]
    raise HTTPException(404, '没有可查看的报警前画面。')


def original(db, p, app, task, signal, index):
    if 0 <= index < LIMIT:
        _, parts, _, _ = _verified(db,p,app,task,signal)
        if index < len(parts):
            return Response(parts[index], media_type='image/jpeg', headers={
                'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff',
                'Content-Security-Policy': "default-src 'none'"})
    raise HTTPException(404, '没有可查看的报警前画面。')


def impressions(db, p, app, task, signal, body=None):
    from .fire_alarm_areas import display

    # The task and window locks serialize writes with reassignment, expiry and corrections.
    # A note is never a training label, an incident finding or a dispatch decision.
    entry, parts, reading, photo = _verified(db, p, app, task, signal, lock=body is not None)
    info = entry.data['info']
    binding = digest([task.id, task.release_id, entry.id, entry.scope, signal, info])
    # Only the authenticated alarm can supply a location. A change in any box or
    # ordering invalidates the selection, even when its ordinal is unchanged.
    regions = display(db, p, app, reading, photo).get('smoke_regions', [])
    places = {digest([binding, regions, j]): r for j, r in enumerate(regions)} if len(regions) > 1 else {}
    if body and body.place is not None and body.place not in places:
        raise HTTPException(409, '报警位置已变化，请重新打开画面。')
    records = select(Audit).filter_by(workspace_id=p.workspace_id, action=_NOTE, object_id=entry.id)
    last = db.scalar(records.order_by(Audit.data['version'].as_integer().desc()).limit(1))
    version, values = 0, {}
    if last:
        version = last.data['version']
        values = last.data['values']
        if last.data['proof'] != digest([binding,version,values]):
            raise HTTPException(409,'原画面或初判记录已变化，请重新核对。')
        if any(':' in k and k.split(':', 1)[1] not in places for k in values):
            raise HTTPException(409, '报警位置已变化，请重新打开画面。')
    if body is not None:
        if body.index >= len(parts):
            raise HTTPException(422,'请选择报警前的画面。')
        key = str(body.request_id)
        # Preserve idempotency for existing whole-frame requests, including undo.
        payload = body.model_dump(mode='json', exclude={'place'} if body.place is None else set())
        signature = digest([binding,p.user_id,payload])
        previous = db.scalar(records.where(Audit.data['request'].as_string()==key))
        if previous:
            if previous.actor_id != p.user_id or previous.data['signature'] != signature:
                raise HTTPException(409,'提交内容已变更，请重新核对。')
        else:
            if body.version != version:
                raise HTTPException(409,'已有新初判，请先查看。')
            values = dict(values)
            position = str(body.index) if body.place is None else f'{body.index}:{body.place}'
            if body.note is None:
                values.pop(position,None)
            else:
                values[position] = dict(note=body.note,actor=p.user_id)
            version += 1
            audit(db,p,_NOTE,entry.id,dict(task=task.id,signal=signal,request=key,signature=signature,
                version=version,position=body.index,values=values,proof=digest([binding,version,values]),
                **({'place': body.place, 'region': places[body.place]} if body.place else {})))

    def visible(mark):
        return dict(note=mark and mark['note'],
                    by=('me' if mark['actor']==p.user_id else 'other') if mark else None)

    result = []
    for i,frame in enumerate(info['frames']):
        row = dict(index=i, at=frame['at'], **visible(values.get(str(i))))
        if places:
            row['marks'] = [visible(values.get(f'{i}:{place}')) for place in places]
        result.append(row)
    if entry.expires_at <= now():
        raise HTTPException(404,'没有可查看的报警前画面。')
    if body is not None:
        db.commit()
    response = dict(version=version,frames=result)
    if places:
        response['places'] = [dict(key=key, region=value) for key, value in places.items()]
    return response

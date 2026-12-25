"""Short camera leases. A stalled RTSP connection never blocks the alarm worker."""
from datetime import datetime, timedelta
import hashlib
import logging
import threading
import time

from fastapi import HTTPException
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from .contracts import digest
from .fire_joint_dispatch import independent
from .config import settings
from .db import engine
from . import fire_area_guard, fire_batch_locations as locations
from .fire_batch_locations import primary as _alarm_box
from .fire_visibility import visibility_status, picture_issue, breaks_view, unconfirmed
from .fire_media_clock import ReadPermit, arrival_breaks
from . import fire_temporal_locations as temporal_locations
from .fire_watch_focus import location as watch_location, weak_detail
from .fire_signal import interrupted as break_track, update as signal_update
from .industry_automation import IndustryAlarm, IndustryAutomation
from .industry_camera import coverage, task_point
from .industry_camera_reports import CameraReport, lock_photos, receive, _ACTION
from .industry_observation import IndustryObservationGrant
from .industry_preview import _ACTIVE
from .industry_task_models import IndustryTask
from .industry_video import (SECONDS, STANDARD_SECONDS, CONTINUOUS_SECONDS, IndustryVideoWatch as Watch,
                             _bound, _check_channel, _permit, consent_matches, eligible, models, permission)
from .industry_video_inference import capture, infer
from .industry_video_segment import read_segment
from .industry_worker import _Authority, _authorized
from . import fire_stream_recheck as recheck, media_monitor
from .models import (Audit, Capability, DomainInstance, MediaChannel, MediaGateway,
                     Observation, now, uid)
from .services import audit, scoped
from .video_read_boundary import guard, read_closed, reserve, ReadBudgetWait
from .video_reader_lease import live_readers

logger = logging.getLogger(__name__)
_lock = threading.Lock()
_running = {}
_handoffs = {}
_LONG_SEGMENT_LIMIT = 4
_EXPANDED_SEGMENT_SECONDS = 30
_MAX_TURNS = 8
_CLAIM_SECONDS = 10


def handoff_due(workspace):
    """Avoid a full idle poll just when a continuous reader will yield its slot."""
    with _lock:
        current = time.monotonic()
        return any(_running.get(reader) == workspace and -5 <= end-current <= 4
                   for reader,end in _handoffs.items())


def _waiting_supplements(data):
    pending = dict(data.get('supplement_wait') or {})
    legacy = data.get('retry_supplement') or {}
    if legacy.get('key'):
        pending.setdefault(legacy['key'], legacy.get('after', ''))
    at = now().isoformat()
    return {key: until for key, until in pending.items() if until > at}


def _supplement(db, p, grant, data):
    """Use the original signal, not subsequent readings from assisting cameras."""
    from .fire_notice import live_case
    view = grant.data.get('camera_view')
    if not view:
        return None
    tasks = db.scalars(select(IndustryTask).where(
        IndustryTask.workspace_id == p.workspace_id, IndustryTask.app_id == grant.app_id,
        IndustryTask.release_id == grant.release_id, IndustryTask.urgent.is_(True),
        IndustryTask.subject == grant.data['subject'], IndustryTask.status.in_(['pending', 'in_progress']),
        live_case(IndustryTask), independent())
        .order_by(IndustryTask.created_at.desc()).limit(50))
    waiting = _waiting_supplements(data)
    for task in tasks:
        if 'business_keys' in grant.data and task.business_key not in grant.data['business_keys']:
            continue
        point = task_point(db, p, task)
        state, reason = coverage(view, point)
        if state != 'inside':
            continue
        key = digest([task.id, point['revision']])
        if key in data.get('covered', []) or key in waiting:
            continue
        origin = db.scalar(select(Observation).join(IndustryAlarm, IndustryAlarm.signal_id == Observation.id)
            .where(IndustryAlarm.task_id == task.id, IndustryAlarm.workspace_id == p.workspace_id,
                IndustryAlarm.release_id == grant.release_id, Observation.workspace_id == p.workspace_id)
            .order_by(IndustryAlarm.created_at, IndustryAlarm.id).limit(1))
        if not origin or origin.entity_id != grant.entity_id or origin.source_id == grant.source_id:
            continue
        other, own = (scoped(db, Capability, k, p) for k in (origin.source_id, grant.source_id))
        if (other.namespace, other.name) == (own.namespace, own.name):
            continue
        provenance = db.scalar(select(Audit).filter_by(workspace_id=p.workspace_id,
            action='industry.video.frame', object_id=origin.id))
        if provenance and provenance.data.get('endpoint') == data['endpoint']:
            continue
        return dict(key=key, reason=reason, task_id=task.id)
    return None


def _authorized_read(db, p, identity, lease, receipt=None, node=None, *, checking=False):
    # reserve() serializes budget changes with the node transaction lock.
    # Camera reads only consult the common application and gateway.
    # FOR SHARE still excludes edits, release changes and revocation. Writes
    # keep the grant, watch and channel exclusive from the outset, before
    # taking any of the workspace's per-photo duplicate locks.
    if checking and not receipt:
        raise HTTPException(409)
    # Lock parents before children. Repeat all join predicates on the locked
    # grant so a concurrent rebind cannot carry the old app into a new watch.
    Grant = IndustryObservationGrant
    scope = p.workspace_id
    parents = db.execute(select(DomainInstance, IndustryAutomation, Grant.id)
        .select_from(DomainInstance)
        .join(IndustryAutomation, IndustryAutomation.app_id == DomainInstance.id)
        .join(Grant, Grant.app_id == DomainInstance.id)
        .join(Watch, Watch.grant_id == Grant.id)
        .where(Watch.id == identity, Watch.workspace_id == scope, Grant.workspace_id == scope,
               IndustryAutomation.workspace_id == scope, DomainInstance.workspace_id == scope,
               Grant.release_id == IndustryAutomation.release_id)
        .with_for_update(read=True, of=(DomainInstance, IndustryAutomation))
        .execution_options(populate_existing=True)).one_or_none()
    if not parents:
        raise HTTPException(409)
    instance, opt, grant_id = parents
    locked = db.execute(select(Grant, Watch).select_from(Grant).join(Watch, Watch.grant_id == Grant.id)
        .where(Watch.id == identity, Watch.workspace_id == scope, Grant.workspace_id == scope,
               Grant.id == grant_id, Grant.app_id == instance.id, Grant.release_id == opt.release_id)
        .with_for_update(read=checking, of=(Grant, Watch))
        .execution_options(populate_existing=True)).one_or_none()
    if not locked:
        raise HTTPException(409)
    grant, row = locked
    if (instance.status != _ACTIVE or instance.active_release_id != grant.release_id
            or not row.enabled or row.data.get('lease') != lease or row.actor_id != p.user_id
            or row.due <= media_monitor.clock(db) or not _bound(row, grant, opt, models())):
        raise HTTPException(409)
    app = _authorized(db, p, instance, opt, shared_lock=True)
    if not eligible(db, p, app, grant):
        raise HTTPException(409)
    channel = scoped(db, MediaChannel, row.channel_id, p, not checking, shared_lock=checking)
    gateway = scoped(db, MediaGateway, channel.gateway_id, p, shared_lock=True)
    if node:
        node.guard(db, row, gateway)
    if receipt:
        # guard recomputes live authority, including every binding for the
        # physical source, and verifies the ticket against it on each call.
        _check_channel(channel, gateway)
        ticket = guard(db, p, receipt)
        proof = ticket.data['receipt']['authority']
        if (ticket.channel_id != channel.id or ticket.request_key != 'watch:'+lease
                or row.data.get('receipt') != receipt or proof['mode'] != 'automatic'
                or ticket.data['receipt']['request']['mode'] != 'automatic'):
            raise HTTPException(409)
        _permit(app, grant, proof)
    else:
        proof = permission(db, p, app, grant, channel, gateway)
    if not consent_matches(row, grant, proof):
        raise HTTPException(409)
    return row, grant, app, channel, gateway


def _urgent_candidates(workspace, ready):
    from .fire_notice import live_case
    from .industry_desk import IndustryDeskRecord as Desk
    grant = IndustryObservationGrant
    pending = select(IndustryTask.id).where(
        IndustryTask.workspace_id == workspace, IndustryTask.app_id == grant.app_id,
        IndustryTask.release_id == grant.release_id, IndustryTask.subject == grant.data['subject'].as_string(),
        IndustryTask.urgent.is_(True), IndustryTask.status.in_(['pending', 'in_progress']),live_case(IndustryTask), independent(),
        select(Desk.id).where(Desk.workspace_id == workspace, Desk.task_id == IndustryTask.id,
            Desk.app_id == IndustryTask.app_id, Desk.kind == 'place').exists()).exists()
    return ready.join(grant).where(grant.workspace_id == workspace, grant.bound.is_(True),
        grant.data['camera_view']['heading'].as_string().is_not(None), pending,
        Watch.data['lease'].as_string().is_(None), Watch.data['issue'].as_string().is_(None))


def _urgent_camera(db, workspace, ready, head):
    """Look for another source that can see a confirmed urgent incident."""
    grant = IndustryObservationGrant
    candidates = _urgent_candidates(workspace,ready)
    if head:
        candidates = candidates.where(Watch.id != head.id)
    for candidate in db.scalars(candidates.order_by(Watch.due,Watch.id)):
        p = _Authority(workspace, candidate.actor_id)
        binding = scoped(db, grant, candidate.grant_id, p)
        if not _supplement(db, p, binding, candidate.data):
            continue
        # Recheck after locking. A simultaneous stop, claim or completed
        # supplement must be observed before allocating a read.
        row = db.scalar(ready.where(Watch.id == candidate.id).with_for_update(skip_locked=True)
                        .execution_options(populate_existing=True))
        if not row or row.data.get('lease') or row.data.get('issue') or row.actor_id != p.user_id:
            continue
        db.refresh(binding)
        if extra := _supplement(db, p, binding, row.data):
            return row, extra
    return None, None


def _due(db):
    # A live reader gets time to finish scoring. If its session disappeared,
    # skip only that grace period. The original capture deadline still holds.
    current = media_monitor.clock(db)
    unowned = Watch.data['lease'].as_string().is_(None)
    lock = Watch.data['reader_lock'].as_integer()
    dead = ~unowned & lock.is_not(None) & lock.not_in(live_readers(db))
    end = Watch.data['stream_until']
    return ((Watch.due <= current) | dead) & (
        unowned | end.as_string().is_(None) | (end.as_float() <= current.timestamp()))


def _claim(workspace, node=None):
    with Session(engine()) as db, db.begin():
        ready = select(Watch).where(Watch.workspace_id == workspace, Watch.enabled.is_(True))
        if node:
            ready = node.filter(db, workspace, ready)
        due = ready.where(_due(db))
        # A dead reader cannot finish inference. _due still fences capture
        # until the decoder deadline, but the old 30 s processing grace must
        # not let the same healthy cameras jump ahead on every rotation.
        priority = case((Watch.data['lease'].as_string().is_not(None),
                         func.least(Watch.due, func.to_timestamp(Watch.data['stream_until'].as_float()))),
                        else_=Watch.due)
        head = db.scalar(due.order_by(priority, Watch.id).limit(1).with_for_update(skip_locked=True))
        # Each ordinary head may yield once per priority class, across worker
        # restarts. Its original due time and monitoring consent stay intact.
        yielded = set(head.data.get('yielded_to', ())) if head else set()
        row = head
        extra = None
        if head and not head.data.get('requested') and 'request' not in yielded:
            request = db.scalar(due.where(Watch.data['requested'].as_boolean().is_(True),
                Watch.data['lease'].as_string().is_(None))
                .order_by(Watch.data['checked'].as_string(), Watch.due, Watch.id)
                .limit(1).with_for_update(skip_locked=True))
            if request:
                row = request
                yielded.add('request')
        if row:
            p = _Authority(workspace, row.actor_id)
            grant = scoped(db, IndustryObservationGrant, row.grant_id, p)
            extra = _supplement(db, p, grant, row.data)
        if not extra and 'supplement' not in yielded and not (row and row.data.get('requested')):
            urgent, extra = _urgent_camera(db, workspace, ready, head)
            if urgent:
                row = urgent
                yielded.add('supplement')
        if not row:
            return None
        if head and row.id != head.id:
            head.data = {**head.data, 'yielded_to': sorted(yielded)}
        token = uid()
        if row.data.get('requested'):
            row.data = recheck.refresh(row.data, media_monitor.clock(db))
        if row.data.get('lease'):
            # Another node may have started after the scheduler's lock snapshot.
            # Check again with the camera row locked before displacing its owner.
            if row.due > media_monitor.clock(db) and row.data.get('reader_lock') in live_readers(db):
                return None
            # A worker died before committing this sample. Its outcome is unknown.
            opened = bool(row.data.get('stream_until'))
            audit(db, _Authority(workspace,row.actor_id), 'industry.video.reclaimed', row.id,
                  dict(stage='reading' if opened else 'opening', receipt=row.data.get('receipt') if opened else None))
            # An unassigned poll that stopped before its reservation has no
            # camera read to replay. Keep its original deadline on reclaim.
            data = break_track(row.data)
            data['recovery_alarm_pending'] = True
            unopened = (not opened and not data.get('reader_lock') and not data.get('continuous')
                        and data.get('requested') and recheck.pending(data))
            row.data = data if unopened else recheck.fail(data)
        claimed = media_monitor.clock(db)
        row.data = {**row.data, 'lease': token, 'stream_until': None,
                    'reader_lock':node.lock if node else None}
        row.data.pop('yielded_to', None)
        # No decoder can start before a second, fenced reservation transaction.
        row.due = claimed + timedelta(seconds=_CLAIM_SECONDS)
        return _Authority(workspace, row.actor_id), row.id, token, extra


def _sequence(row, stamp, results, chosen, extra, *, dip=None):
    """Track uninterrupted small plumes even between published observations."""
    from .smoke_sequence import _aligned, _box
    from .industry_incidents import VIDEO_GAP
    # A recovered camera cannot resume the pre-outage track. The first
    # fully verified batch after recovery can anchor a new track immediately.
    prior = None if row.data.get('issue') or row.data.get('alarm_interrupted') else row.data.get('plume')
    box = _box(chosen.get('follow_up_box'))
    if (extra or row.data.get('requested') or not box
            or (box[2]-box[0]) * (box[3]-box[1]) >= .15):
        return None
    for result in results:
        if result is dip:
            continue
        other = _box(result.get('follow_up_box'))
        if (not result['alarm'] or result['category'] != 'alert' or not other
                or result.get('secondary_score') is None or not _aligned(box, other, .5)):
            return None
    try:
        if (prior and timedelta(0) < stamp - datetime.fromisoformat(prior['at']) <= VIDEO_GAP
                and _box(prior['origin']) and _box(prior['box']) and prior.get('last')
                and _aligned(box, prior['origin'], .5) and _aligned(box, prior['box'], .5)):
            return {**prior, 'box': list(box), 'at': stamp.isoformat()}
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        pass  # A damaged continuity hint must never block the next alarm.
    if dip is None:
        return dict(origin=list(box), box=list(box), at=stamp.isoformat())


def _temporal(result):
    interval = (result.get('temporal_review') or {}).get('media_interval_us')
    return (not result.get('view_changed') and result.get('visibility') == 'detail' and result.get('category') == 'weak'
            and not result['alarm'] and not result['follow_up']
            and type(interval) is int and 2000000 <= interval <= 6000000)


def _last_alarm(db, p, row, grant, results):
    """Older watches retained broad positions on the published frame only."""
    last = row.data.get('sent')
    if not (last and last.get('alarm') and 'box' not in last and last.get('signal')
            and not last.get('signal_missing') and any(_alarm_box(r) for r in results)):
        return last
    from .industry_incidents import _frame_audit
    from .fire_notice import marker, authorized_frame
    from .models import VideoReadReservation
    from .observation_integrity import CHECK_ERRORS
    from .smoke_sequence import _box
    from .video_read_boundary import checked
    try:
        frame = _frame_audit(db, p, last['signal'], 'industry.video.frame')
        if (frame.get('category') != 'broad' or frame.get('watch') != row.id
                or frame.get('alarm_grant') != grant.id or frame.get('signal_missing')
                or frame.get('alarm_watch') != marker(row, grant) or not (box := _box(frame.get('box')))):
            return last
        # Each new read has a different receipt. Check the one that produced the old photo.
        receipt = checked(scoped(db, VideoReadReservation, frame['receipt'], p))
        proof = receipt.data['receipt']['authority']
        if (receipt.actor_id == row.actor_id and receipt.channel_id == row.channel_id
                and receipt.request_key.startswith('watch:') and digest(proof) == row.data['proof']
                and receipt.data['receipt']['request']['mode'] == 'automatic'
                and authorized_frame(row, grant, proof, datetime.fromisoformat(last['at']), receipt, frame)):
            return {**last, 'box': list(box)}
    except CHECK_ERRORS + (AttributeError, OverflowError):
        return last
    return last


def _new_location(last, result):
    from .smoke_sequence import _aligned, _box
    if last and last.get('alarm') and (old:=_box(last.get('box'))) and (box:=_alarm_box(result)):
        return not _aligned(old,box,0)
    return False


def _restart_changed_view(data, last, result):
    """A new location or quiet interval can rearm a sustained change of view."""
    latest = data.get('latest') or {}
    return bool(not last or not last['alarm'] or not (last.get('view_changed') or last.get('view_unverified'))
                or data.get('issue') or data.get('recovery_alarm_pending') or not latest.get('alarm')
                or not (latest.get('last_view_changed') or unconfirmed(latest))
                or _new_location(last, result))


def _reported(db, p, hashes):
    sha = Audit.data['sha'].as_string()
    return set(db.scalars(select(sha).where(Audit.workspace_id == p.workspace_id,
        Audit.action == _ACTION, Audit.created_at >= now()-timedelta(days=1), sha.in_(set(hashes)))))


def _secondary_repeat(result):
    # Detector evidence only. A clock-verified temporal pair has its own rules.
    return (result.get('observation_issue') == 'secondary_repeat'
            and result.get('category') == 'weak' and result.get('support_count', 0) >= 2
            and not result.get('signal_missing') and not result.get('alarm') and not result.get('view_changed')
            and result.get('visibility') not in ('limited', 'unknown'))


def _fits_request(result):
    return not (result.get('signal_missing') or breaks_view(result)
                or result.get('view_check') or picture_issue(result))


def _select_frame(db, p, batch, results, requested, last=None, *, threshold=None, supplement=False,
                  known=(), old=None, additions=None, separate_hints=()):
    """A replayed peak must never crowd out a fresh alarm in the same burst."""
    def tier(r):
        # A second detector can flag smoke while the primary is nearly silent.
        # Only compare probabilities and recent bytes within the same urgency.
        weak = not r['alarm'] and r.get('category') == 'weak'
        fit = not supplement or _fits_request(r)
        return (r['alarm'], not r.get('signal_missing'), fit, r['follow_up'],
                not requested and _temporal(r), bool(r.get('learned')), _secondary_repeat(r), weak,
                weak and r.get('visibility') not in ('limited','unknown'))

    usable = [i for i, r in enumerate(results) if r['alarm'] or not r.get('signal_missing')]
    def priority(i):
        r = results[i]
        alarm, live, fit, follow, timed, *kind = tier(r)
        # Keep this tie-break outside tier(): a duplicate close-up must
        # still yield to an unseen photo of equal urgency.
        detail = weak_detail(r, threshold) if not requested else None
        # No alarm is vetoed here. When several regions persist, keep
        # the current photo ahead of its peers. Any new location wins.
        location = 2 if _new_location(last, r) else 1
        if location == 2 and locations.present(_alarm_box(r), known):
            location = 0
        return (alarm, live, fit, location, (additions or {}).get(i, 0), follow, timed,
                timed and i in separate_hints, *kind, not r.get('view_changed'),
                detail == 'localized', r['smoke_probability'], i)
    ranked = sorted(usable or range(len(batch)), key=priority, reverse=True)
    first = ranked[0]
    if len(ranked) == 1 or not (requested or results[first]['alarm'] or results[first]['follow_up']
                                or results[first].get('learned') or results[first].get('category') == 'weak'):
        return first
    # Never trade a replayed alarm for a non-alarm or a review for a clear.
    candidates = {i: hashlib.sha256(batch[i][1]).hexdigest() for i in ranked
                  if tier(results[i]) == tier(results[first]) or
                  (supplement and results[first]['alarm'] and results[i]['alarm']
                   and not results[i].get('signal_missing'))}
    if len(set(candidates.values())) < 2:
        return first
    if old is None:
        old = _reported(db, p, candidates.values())
    return next((i for i, sha in candidates.items() if sha not in old), first)


def _save_original(db, p, row, grant, stamp, image, alarm, node):
    from .evidence import save_camera_alarm, save_evidence
    if not alarm:
        return save_evidence(db, p, image, 'image/jpeg')
    # Isolate even a failure after the Evidence row was flushed. Only retry
    # local storage, never capture, inference, authorization or receive().
    lease, receipt = row.data['lease'], row.data['receipt']
    with db.begin_nested() as savepoint:
        try:
            return save_camera_alarm(db, p, image)
        except (InterruptedError, BlockingIOError, TimeoutError):
            if not lease or not receipt:
                raise
            savepoint.rollback()
    # Reuse this transaction's locks. A new session would wait for our own
    # watch lock. Verify the original ticket, node and deadline once more.
    _authorized_read(db, p, row.id, lease, receipt, node)
    if stamp < now() - timedelta(seconds=grant.data['max_age_seconds']):
        raise HTTPException(422, '画面已超出监测有效期。')
    return save_camera_alarm(db, p, image)


def _publish_photo(db, p, row, grant, app, data, stamp, image, result, sequence, *,
                   multiple=False, plume=None, matched=False, extra=None, requested_view=None, single=False,
                   separate_area=False, node=None):
    """Keep each alarm on the same authenticated path, including its original and review."""
    from .fire_repeat import advance
    from .fire_review import register, _features
    alarm = result['alarm']
    missing = result.get('signal_missing')
    changed = bool(result.get('view_changed'))
    issue = picture_issue(result)
    sha = hashlib.sha256(image).hexdigest()
    try:
        photo = _save_original(db, p, row, grant, stamp, image, alarm, node)
    except HTTPException as exc:
        # Only a local image format/size rejection belongs to this photo.
        # Never isolate or downgrade an authorization or receipt failure.
        if multiple and exc.status_code in (413, 415):
            raise ValueError('Invalid camera image') from exc
        raise
    body = CameraReport(source_id=grant.source_id, entity_id=grant.entity_id,
        extractor_id=grant.extractor_id, release_id=grant.release_id, observed_at=stamp,
        startup_mode='automatic', request_id=uid(), smoke_probability=result['smoke_probability'],
        evidence_id=photo.id, sha256=sha)
    signal = receive(db, p, grant.app_id, body, worker_app=app)['id']
    continuity = None
    if plume:
        plume.setdefault('first', signal)
        continuity = dict(first=plume['first'], previous=plume.get('last'), version=row.version)
        plume['last'] = signal
    from .fire_notice import marker
    from .fire_alarm_areas import capture as alarm_areas
    from .fire_sparse import sample as sparse_sample
    from .fire_poll_area import attach as poll_stamp
    repeat = advance(data,sequence,stamp,result,signal) if sequence is not None and not multiple else None
    audit(db, p, 'industry.video.frame', signal, dict(endpoint=data['endpoint'], watch=row.id,
        review_features=digest(_features(result,row,grant)), referral_view=data.get('referral_view'),
        **(dict(picture_issue=issue) if issue else {}),
        **(dict(supplement_task=requested_view['task_id'], supplement_key=requested_view['key'],
                supplement_grant=grant.id, supplement_version=grant.version)
           if requested_view and (extra or alarm) else {}),
        **(alarm_areas(row, grant, signal, photo, result, stamp,
                       multiple=multiple or separate_area, single=single) if alarm and not extra else {}),
        **(dict(signal_missing=True) if missing else {}),
        **(dict(view_changed=True) if changed else {}),
        **(dict(view_unverified=True) if not changed and breaks_view(result) else {}),
        **(dict(repeat_of=repeat) if repeat else {}),
        **(dict(alarm_watch=marker(row,grant),alarm_grant=grant.id) if alarm else {}),
        **(poll_stamp(data,signal,sha,marker(row,grant)) if alarm and not multiple and sequence is None else {}),
        **(sparse_sample(signal,data['receipt'],sequence,result,sha) if single else {}),
        **(dict(segment_batch=sequence) if sequence is not None else {}),
        **(dict(media_clock=result['media_clock']) if 'media_clock' in result else {}),
        **(dict(reader_received_at=result['reader_received_at']) if 'reader_received_at' in result else {}),
        **(dict(adjacent=result['adjacent']) if 'adjacent' in result else {}),
        continuity=continuity,
        category=result['category'], models=data['models'], receipt=data['receipt'],
        secondary=result['secondary_score'], box=result.get('follow_up_box'), reason=result['reason']))
    # The photo and its signal are retained above. A scene outside the
    # confirmed view cannot teach this camera's local review model.
    if not (missing or breaks_view(result) or issue in ('stale','frozen') or (requested_view and issue)) and (
            'adjacent' not in result or result.get('view_stable') is True):
        register(db,row,grant,signal,stamp,photo,result,extra,
                 temporal=result['temporal_review'] if matched else None)
    return signal


def _publish_locations(db, p, row, grant, app, data, batch, results, sequence, picks,
                       *, request=None, target=None, node=None):
    """A damaged image cannot undo other primary alarms, regardless of score order."""
    saved = {}
    # All chosen reports commit together. Enqueue them in capture order, so
    # the highest score cannot make a sibling look like a late arrival.
    ordered = sorted(picks, key=lambda i: (batch[i][0], i))
    for i in ordered:
        try:
            with db.begin_nested():
                extra = request if i==target else None
                signal = _publish_photo(db,p,row,grant,app,data,*batch[i],results[i],sequence,
                                        multiple=True,extra=extra,requested_view=extra,node=node)
            saved[i] = signal
        except HTTPException:
            raise
        except Exception as exc:
            if i == ordered[-1] and not saved:
                raise  # The normal camera retry path handles a completely failed read.
            audit(db,p,'industry.video.photo_failed',row.id,
                  dict(grant=grant.id, receipt=data['receipt'], at=batch[i][0].isoformat(),
                       error=type(exc).__name__))
            logger.warning('Separate camera photo unavailable (%s)',type(exc).__name__)
    # The first surviving priority pick still represents the camera status.
    return {i: saved[i] for i in picks if i in saved}


def _request_index(batch, results, picks, groups, reported):
    # Prefer a primary alarm that will be delivered. A quiet photo may only
    # answer from a separate, positively verified stretch without an alarm.
    fit = [i for i in picks if _fits_request(results[i])]
    if fit or not groups or not results[picks[0]]['alarm']:
        return next(iter(fit), None)
    occupied = {groups[i] for i,r in enumerate(results) if r['alarm']}
    for i in reversed(range(len(results))):
        r = results[i]
        if (groups[i] not in occupied and r.get('view_stable') is True
                and r.get('visibility')=='detail' and _fits_request(r)
                and hashlib.sha256(batch[i][1]).hexdigest() not in reported
                and all(batch[i][1]!=batch[j][1] for j in picks)):
            return i


def _settle_request(data, request, stamp, *, duplicate=False):
    waiting = _waiting_supplements(data)
    data.pop('retry_supplement',None)
    if stamp is None or duplicate:
        waiting[request['key']] = (now()+timedelta(seconds=30)).isoformat()
    else:
        waiting.pop(request['key'],None)
        data['covered'] = (data.get('covered',[])+[request['key']])[-64:]
    data['supplement_wait'] = waiting
    if stamp is not None:
        data['supplement'] = dict(at=stamp.isoformat(),basis=request['reason'],task_id=request['task_id'],
                                  duplicate=duplicate)


def _post(db, p, row, grant, app, batch, results, extra, *, sequence=None, before=None, neighbors=None,
          area_window=None, node=None):
    if extra and extra != _supplement(db, p, grant, row.data):
        raise HTTPException(409)
    relocking = row.data.get('area_bound') and not row.data.get('area_hold')
    if sequence is not None or row.data.get('area_hold'):
        fire_area_guard.persist(db, row, results, area_window)
    from .fire_review import boost
    checking = False
    if recheck.pending(row.data) or (sequence is None and row.data.get('requested')):
        row.data, checking = recheck.due(row.data, batch, media_monitor.clock(db), poll=sequence is None)
    manual = bool(extra or row.data.get('requested'))
    cuts = arrival_breaks(row.data,batch) if sequence is not None else set()
    # On re-entry the same view status must govern the original, its
    # downstream evidence and the screen. Initial cold start remains checking.
    latest = row.data.get('latest') or {}
    # The selected alarm may precede a pan in the same batch. The next
    # startup comparison cannot restore the original location by itself.
    pending = latest.get('last_view_changed') or unconfirmed(latest)
    for i, result in enumerate(results):
        result.pop('wide_hint',None)  # Computed locally only after selecting the photo.
        if i in cuts or i in (getattr(batch,'cuts',None) or ()):
            pending = True
        if pending and result.get('view_check')=='checking':
            result['view_check'] = 'unconfirmed'
        if breaks_view(result):
            pending = True
        elif result.get('view_stable') is True:
            pending = False
    boost(db,row,grant,[r for r in results if not r.get('signal_missing') and not breaks_view(r)])
    from .fire_sampling import hide_suggestions
    rank_weak = not (manual or checking or any(hide_suggestions(row,t) for t,_ in batch))
    threshold = grant.data['threshold'] if rank_weak else None
    last = _last_alarm(db, p, row, grant, results)
    window = min(180, grant.data['max_age_seconds']*.8)
    from .fire_notice import marker
    # Select the independent alarm photos before assigning the one task receipt.
    stable = (not cuts.difference({0})
              and not any(breaks_view(r) or r.get('signal_missing') for r in results))
    multi = sum(bool(_alarm_box(r)) for r in results) > 1
    # A single primary alarm can also precede or follow an interruption.
    groups = locations.stretches(results, cuts) if not stable else None
    if groups and len({groups[i] for i,r in enumerate(results) if r['alarm']})>1:
        multi = True
    positions = locations.details(row,grant,batch,results) if stable and not manual else {}
    known, old = [], None
    if multi or (extra and groups):
        # Lock only when several originals could be delivered. The reads and
        # the authority check already hold the grant and watch for this transaction.
        hashes = [hashlib.sha256(raw).hexdigest() for (_, raw), r in zip(batch,results,strict=True)
                  if r['alarm'] or extra]
        lock_photos(db,p,hashes)
        old = _reported(db,p,hashes)
    if (stable and (multi or positions or row.data.get('alarm_peers'))
            and not (cuts or row.data.get('issue') or row.data.get('alarm_interrupted'))):
        known = locations.visible(row.data,last,results,batch[-1][0],window,marker(row,grant),positions)
    additions = locations.additions(positions,known)
    review_window = None
    separate_hints = set()
    if neighbors is not None:
        # This memory is local to a continuous read and cleared by the caller
        # on broken media clocks. No pairing across blind or manual reads.
        if stable and rank_weak and not cuts and temporal_locations.uninterrupted(results):
            binding = marker(row, grant), row.data['receipt']
            review_window = temporal_locations.window_for(neighbors, binding, sequence)
            pairs = review_window.candidates(row, batch, results, grant.data['threshold'])
            separate_hints = review_window.additional(pairs, row.data.get('last_temporal'))
        else:
            neighbors.pop('temporal', None)
    index = _select_frame(db, p, batch, results, extra or row.data.get('requested'), last,
                          threshold=threshold, supplement=bool(extra), known=known, old=old, additions=additions,
                          separate_hints=separate_hints)
    others = []
    if (groups and not groups[0] and not row.data.get('issue') and not row.data.get('alarm_interrupted')):
        prefix = groups.count(0)
        known = locations.visible(row.data, last, results[:prefix], batch[prefix-1][0], window,
                                  marker(row, grant), prefix=True)
    if multi:
        index, others = locations.select(batch,results,index,known,old,grant.data['threshold'],positions,
                                          groups=groups)
        if groups:
            index,others = locations.separate_views(batch,results,index,others,groups,old,known)
        if groups and groups[index]:
            known.clear()
        if groups and others and breaks_view(results[0]) and 0 not in cuts:
            # A return to the fixed view does not rearm the preceding pan.
            # Secondary deliveries bypass the preview's reminder check below.
            others = [i for i in others if groups[i] != groups[0]
                      or _restart_changed_view(row.data, last, results[i])
                      or (batch[i][0]-datetime.fromisoformat(last['at'])).total_seconds() >= window]
    request = extra
    picks = [index,*others]
    target = _request_index(batch,results,picks,groups,old or set()) if request else None
    # A scheduled rotation or a clock jump can break continuity without
    # reporting a camera failure. Keep the last photo and its byte deduplication.
    if any(i <= index for i in cuts):
        row.data = break_track(row.data)
    stamp, image = batch[index]
    result = results[index]
    sha = hashlib.sha256(image).hexdigest()
    data = {**row.data, 'lease': None, 'issue': None, 'attempts': 0, 'requested': False}
    # A view break invalidates location continuity, not reception. Stamp only
    # the selected photo; later clear frames must not rewrite that evidence.
    changed = breaks_view(result)
    view_break = any(breaks_view(r) for r in results)
    gap_before = any(r.get('signal_missing') or breaks_view(r) for r in results[:index])
    gap_after = (any(i > index for i in cuts) or
                 any(r.get('signal_missing') or breaks_view(r) for r in results[index:]))
    if gap_before or gap_after:
        data.pop('repeat_track', None)
        data.pop('last_temporal', None)
    # A stable receipt on either side of a pan is not evidence of a common view.
    # Mixed batches may still publish photos, but their coordinates cannot match
    # a referral from another batch. No alert or duplicate policy is changed here.
    if gap_before or gap_after or any(r.get('observation_issue') in ('stale', 'frozen')
                                     or r.get('view_check') or r.get('comparison_failed')
                                     or r.get('view_stable') is False for r in results):
        data.pop('referral_view', None)
    elif not data.get('referral_view'):
        data['referral_view'] = digest([row.id, data['receipt'], stamp.isoformat(), sequence])
    for change, details in signal_update(data,batch,results):
        audit(db,p,'industry.video.signal.'+change,row.id,dict(grant=grant.id,**details))
    missing = result.get('signal_missing')
    if missing:
        result = {**result, 'reason':'该帧未收到现场画面，请调看其他机位。'}
    issue = picture_issue(result)
    # An unverified single image can raise an alarm in its own right. It
    # cannot fulfill or acquire a location-specific request as provenance.
    extra = request if target==index else None
    requested_view = None if (changed or result.get('view_check') or
                              (target is not None and target!=index)) else request
    alarm = result['smoke_probability'] >= grant.data['threshold']
    if alarm != result['alarm']:
        raise ValueError('threshold mismatch')
    needs = alarm or result['follow_up'] or result.get('learned') or result['category'] == 'weak'
    if last and 'other_wide' in last:
        last = {k: v for k, v in last.items() if k != 'other_wide'}
    if last is not None and last is not data.get('sent'):
        data['sent'] = last
    # A pending recheck becomes manual only once a usable, non-alarm answer
    # exists. Do not charge this photo against the next autonomous match.
    available = not (view_break or issue == 'unconfirmed' or any(r.get('signal_missing') for r in results)
                     or result.get('observation_issue') in ('stale','frozen','low_detail','auxiliary_unavailable'))
    answer = checking and available and not alarm and not extra
    matched = (sequence is not None and not missing and not extra and not answer
               and not row.data.get('requested') and _temporal(result))
    if matched:
        result = {**result, 'reason':'同一位置多次出现疑点，请核对画面。'}
    elif (not alarm and not missing and result['category']=='weak' and not result['follow_up']
          and not result.get('learned') and result.get('support_count',0)<2):
        result = {**result, 'reason':'发现疑似烟雾特征，请结合前后画面核对。'}
    # Only the uninterrupted prefix can repeat a previous alarm. A later
    # break closes that track for the next read, not for this earlier photo.
    comparable = results[:groups.count(0)] if groups else results
    dip = None
    if (alarm and sequence is not None and stable and not cuts and not manual and not checking
            and not others and not positions and not row.data.get('alarm_peers')):
        dip = locations.supported_dip(batch, results, row.data.get('plume'), last, grant.data['threshold'])
    plume = (_sequence(row, stamp, comparable, result, extra, dip=dip)
             if alarm and not gap_before and index < len(comparable) else None)
    # The last published photo can predate a quiet interval. Keep it viewable
    # without treating a later alarm as a repeat, even without a usable box.
    interrupted = gap_before or row.data.get('alarm_interrupted', bool(row.data.get('issue')) or
                               (row.data.get('latest') or {}).get('alarm') is False)
    new_plume = (plume or row.data.get('plume')) and not (plume or {}).get('last')
    data.pop('boundary_signal', None)
    if (alarm and (new_plume or row.data.get('boundary_signal'))
            and not (interrupted or manual or checking or others or positions or data.get('alarm_peers'))
            and index < len(comparable) and locations.boundary_repeat(row.data, last, comparable, stamp, window)):
        new_plume = False
        plume = None
        if not gap_after:
            data['boundary_signal'] = last['signal']
    returning = (stable and data.get('alarm_peers') and
                 locations.returning_preview(data, last, result, marker(row, grant), stamp, window))
    restarted = alarm and (interrupted or new_plume or returning or _new_location(last,result))
    already_sent = (bool(len(known) > 1 or data.get('alarm_peers'))
                    and locations.present(_alarm_box(result), known))
    if already_sent:
        # A surviving small region has no single-plume predecessor. Its own
        # unexpired multi-location receipt still proves it was delivered.
        restarted = False
    # A new annotation can improve photo selection but cannot re-arm
    # a dispatch. Only the usual independent primary conditions apply.
    if changed and alarm:
        restarted = (bool(groups and groups[index]!=groups[0]) or 0 in cuts
                     or _restart_changed_view(row.data,last,result))
    # A clock overlay changes every JPEG on some offline cameras. A further
    # outage notice uses the normal reminder interval. A real alarm bypasses it.
    if missing and alarm:
        restarted = not (last and last.get('signal_missing') and
                         last.get('since') == data.get('signal_outage', {}).get('since'))
    # A different position's preview can expire while this one is still fresh.
    # Only its own verified receipt may hold the normal reminder back.
    fresh_peer = (already_sent and stable and not cuts and not interrupted
                  and not (manual or checking or issue or changed or missing or others)
                  and not additions.get(index))
    publish = restarted or extra or row.data.get('requested') or (needs and not fresh_peer and (
        not last or (alarm and not last['alarm']) or
        (stamp-datetime.fromisoformat(last['at'])).total_seconds() >= window))
    if matched:
        # One extra review opportunity after an isolated weak frame. A recent
        # alarm keeps its own clock. Repeated matches cannot flood the inbox.
        prior = data.get('last_temporal')
        due = not prior or stamp - datetime.fromisoformat(prior) >= temporal_locations.REMINDER
        publish = (not last or not last['alarm'] or publish) and (due or index in separate_hints)
    elif (not publish and last and not last['alarm'] and not alarm
          and (last.get('isolated_hint') or last.get('repeated_hint'))
          and (result['follow_up'] or result.get('learned')
               or (last.get('isolated_hint') and _secondary_repeat(result)))
          and stamp > datetime.fromisoformat(last['at'])):
        # Keep one stronger photo immediately. This replaces only a weak
        # reminder, never a primary alarm or another promoted review.
        publish = True
    # A wide or obscured photo can be followed by one localizable view.
    # Preserve both originals and the original deadline for the next reminder.
    detail = weak_detail(result, threshold)
    clearer = bool(not publish and not matched and last and last.get('isolated_hint')
                   and last.get('needs_detail') and not last['alarm'] and detail == 'localized'
                   and stamp > datetime.fromisoformat(last['at']))
    # A different small area in a later poll can be the first view of smoke.
    # Spend the existing extra-photo slot, retaining the original reminder deadline.
    if (not publish and not clearer and sequence is None and stable and last and last.get('isolated_hint')
            and not last.get('alarm') and not last.get('needs_detail') and not data.get('review_photo')
            and not (manual or checking or answer or issue or changed or missing or others
                     or row.data.get('issue') or row.data.get('signal_outage')
                     or getattr(batch,'interruption',None) or result.get('view_check')
                     or result.get('view_stable') is False)
            and detail=='localized' and result['smoke_probability']<.2):
        from .fire_hints import another_position
        clearer = another_position(db,p,row,grant,last,stamp,image,result)
    if clearer:
        publish = True
    if missing and not alarm:
        publish = False
    # Retain one new non-alarm batch, outside autonomous learning and spot
    # sampling. Leave alarms, alarm context and task supplements unchanged.
    # A gap before a new segment breaks plume continuity, but the first
    # independently usable image is still a valid answer to a fresh request.
    if answer:
        publish = True
        row.data = {**row.data, 'requested':True}
    signals = {}
    failed = False
    if others:
        # Distinct alarms are not steps of one continuous plume. Use one
        # successful photo for camera status, even if the strongest one failed.
        data.pop('repeat_track', None)
        plume = None
        signals = _publish_locations(db,p,row,grant,app,data,batch,results,sequence,picks,
                                     request=request,target=target,node=node)
        failed = len(signals) < len(picks)
        index = next(iter(signals))
        stamp, image = batch[index]
        sha = hashlib.sha256(image).hexdigest()
        result = results[index]
        changed, missing = breaks_view(result), result.get('signal_missing')
        issue = picture_issue(result)
        publish = True
    item = dict(at=stamp.isoformat(), count=len(batch), alarm=alarm, reason=result['reason'],
        score=result['smoke_probability'], category=result['category'],
        degraded=any(entry['secondary_score'] is None for entry in results))
    if any(r.get('view_changed') for r in results):
        item.update(view_changed=True, last_view_changed=bool(results[-1].get('view_changed')))
    from .fire_repeat import advance
    if sequence is not None and not publish:
        advance(data,sequence,stamp,result,None)
    from .fire_poll_area import track as poll_area
    scope = marker(row,grant) if (sequence is None and rank_weak and stable
                                   and not (others or signals or requested_view or data.get('signal_outage'))) else None
    poll_area(data,scope,batch,results)
    if publish:
        if old is None:
            # A concurrent upload of this same frame must be visible to
            # the duplicate check, before receive() can reject the report.
            lock_photos(db, p, [sha])
        duplicate = sha in (old if old is not None else _reported(db, p, [sha]))
        if duplicate:
            item['duplicate'] = True
            data.pop('repeat_track',None)
            data.pop('poll_area',None)
            plume = None
        else:
            if not signals:
                # Only one new original may be due in a multi-location read. The
                # surviving position already has its own photo and reminder clock.
                # Bind the new primary region without changing repeat tracking.
                separate_area = alarm and bool(returning or (multi and known and all(
                    locations.distinct(_alarm_box(result), prior['box']) for prior in known)))
                # Describe only a photo that was already going to be delivered.
                # No extra publication, position claim, or change to the reminder clock.
                if (not alarm and sequence is not None and threshold == .5 and detail == 'wide'
                        and not (matched or issue or changed or missing)):
                    from .fire_wide_sequence import context, highlight
                    if (len(results)==1 or (stable and not cuts)) and highlight(batch,results,index):
                        # An untimed first image can stand on its own. It cannot
                        # be grouped with the first timestamped image after it.
                        wide = context(batch,results,index) if stable and not cuts else None
                        result = dict(result, wide_hint=wide or dict(count=1))
                signals[index] = _publish_photo(db,p,row,grant,app,data,stamp,image,result,sequence,
                    plume=plume, matched=matched, extra=extra, requested_view=requested_view,
                    separate_area=separate_area, node=node,
                    single=bool(sequence and len(batch)==1 and not (manual or checking or others or requested_view)))
            item['signal'] = signal = signals[index]
            if result.get('learned') and not alarm:
                item['reason'] = '与已核实的烟雾画面特征相似，已保存画面，请复核。'
            if matched:
                # Spend the additional slot only on successful delivery. The
                # original temporal reminder and ordinary alarm clocks stand.
                if index not in separate_hints:
                    data['last_temporal'] = stamp.isoformat()
                if review_window is not None:
                    review_window.anchor = None if index in separate_hints else pairs.get(index)
            if not alarm and (manual or row.data.get('requested')):
                # Keep the requested photo accessible without starting, resetting
                # or erasing the autonomous clock and its pending upgrades.
                data['review_photo'] = dict(at=stamp.isoformat(), alarm=False, signal=signal)
            elif clearer:
                data['review_photo'] = dict(at=stamp.isoformat(), alarm=False, signal=signal)
                data['sent'] = {k:v for k,v in last.items() if k!='needs_detail'}
            elif not matched or not last:
                data.pop('review_photo', None)
                data['sent'] = dict(at=stamp.isoformat(), alarm=alarm, signal=signal)
                if (not alarm and not matched and not missing and not changed and not extra and not row.data.get('requested')
                        and result['category']=='weak' and not result['follow_up'] and not result.get('learned')):
                    data['sent']['repeated_hint' if _secondary_repeat(result) else 'isolated_hint'] = True
                    if detail in ('wide', 'obscured'):
                        data['sent']['needs_detail'] = True
                if missing:
                    data['sent'].update(signal_missing=True, since=data.get('signal_outage', {}).get('since'))
                if changed:
                    data['sent']['view_changed' if result.get('view_changed') else 'view_unverified'] = True
                if (location:=_alarm_box(result)):
                    data['sent']['box'] = list(location)
            else:
                # The evidence viewer follows the new image, while sent.at
                # still controls alarm throttling independently.
                data['review_photo'] = dict(at=stamp.isoformat(), alarm=False, signal=signal)
                data['sent'] = {k:v for k,v in last.items() if k not in ('isolated_hint','repeated_hint','needs_detail')}
            if not (missing or changed or extra or row.data.get('requested') or hide_suggestions(row,stamp)):
                focus = watch_location(result,grant.data['threshold'],
                                       result.get('temporal_review') if matched else None)
                if focus:
                    data.get('review_photo',data['sent'])['focus'] = focus
    if request:
        saved = target in signals
        if target is not None and target not in picks:
            # This optional quiet image must not replace the alarm preview,
            # enter alarm tracking, or roll back a successfully saved alert.
            try:
                with db.begin_nested():
                    _publish_photo(db,p,row,grant,app,data,*batch[target],results[target],sequence,
                                   multiple=True,extra=request,requested_view=request)
                saved = True
            except HTTPException:
                raise
            except Exception as exc:
                audit(db,p,'industry.video.photo_failed',row.id,dict(grant=grant.id,
                      receipt=data['receipt'],at=batch[target][0].isoformat(),error=type(exc).__name__))
                item['quality'] = '补查画面未能保存，将重新补查。'
        replayed = target==index and bool(item.get('duplicate'))
        _settle_request(data,request,batch[target][0] if saved or replayed else None,duplicate=replayed)
    if multi or known or positions or groups:
        # Only locations from the last uninterrupted view can mute a repeat
        # on the next read. Recheck the preview after partial write failures.
        if groups:
            known.clear()
            gap_after = groups[index] != groups[-1] or bool(changed or missing)
        for i, delivered in signals.items():
            if not groups or (not gap_after and groups[i] == groups[-1]):
                locations.delivered(known,i,positions,results[i],batch[i][0],delivered)
        locations.remember(data,known,marker(row,grant),after_break=bool(groups))
    else:
        data.pop('alarm_peers', None)
    # Localized instructions must describe the selected image. Camera faults
    # still apply across all images in the current poll.
    quality = next((r.get('observation_reason') for r in reversed(results)
                    if r.get('needs_observation') and r.get('observation_issue')
                    not in ('secondary_repeat','single_frame')), None)
    if (not quality and result.get('needs_observation') and
            not (result.get('observation_issue') == 'single_frame'
                 and (view_break or result.get('view_check') or results[-1].get('view_check')))):
        quality = result.get('observation_reason')
    visibility = visibility_status(results)
    # A detailed picture can still be frozen. A fresh server receipt does
    # not prove that the camera is supplying new images.
    fault = next((r for r in reversed(results)
                  if r.get('observation_issue') in ('stale','frozen')),None)
    if fault:
        item['camera_fault'] = fault['observation_issue']
        item['fault_reason'] = fault.get('observation_reason')
        needs = True
    if matched:
        quality = result['reason']
    if any(r.get('comparison_failed') for r in results):
        item['view_check'] = 'failed'
        quality = '连续画面对比暂不可用，请核对单帧画面。'
    elif unconfirmed(result):
        item['view_check'] = result.get('view_check') or 'unconfirmed'
    elif results[-1].get('view_check'):
        item['view_check'] = results[-1]['view_check']
    if view_break:
        needs = True
    if visibility:
        item['visibility'] = visibility
        # An alarm can be the first picture in a burst. Keep its evidence
        # separate from the last picture, including a clear last picture.
        last_issue = picture_issue(results[-1])
        if issue in ('limited','lower','dark','glare','unknown'):
            item['selected_picture_issue'] = issue
        item['last_picture_issue'] = last_issue if last_issue in (
            'limited','lower','dark','glare','unknown') else None
        if issue == 'lower':
            item['lower_detail_only'] = True
        needs = True
    if state := data.get('signal_outage'):
        item['signal_since'] = state['since']
        item['signal_status'] = 'missing' if state['missing'] else 'returning'
        needs = True
    if result.get('learned'):
        item['review_revision']=result['model_revision']
    if result.get('compute_recovered'):
        item['processor_issue']='加速服务中断，本次由本机处理器完成识别。'
    if any(r.get('review_unavailable') for r in results):
        quality = '补查模型暂不可用，已沿用原识别规则。'
    if failed:
        quality = '另一处疑似烟雾的原图未能保存，请立即调看摄像头。'
    if quality:
        item['quality'] = quality
        needs = True
    # An optional review sample must never change alert, recheck or upload
    # decisions. A savepoint contains storage errors without losing this read.
    if (data.get('sampling') and not extra and not row.data.get('requested') and not alarm
            and not (gap_before or gap_after)):
        from .fire_sampling import collect
        try:
            with db.begin_nested():
                collect(db, row, grant, batch, results)
            data['sample_error'] = False
        except Exception as exc:
            logger.warning('camera spot check failed (%s)', type(exc).__name__)
            data['sample_error'] = True
    if before is not None:
        # Preserve the alarm even if an optional original cannot be retained.
        try:
            if manual or not row.data.get('retain_before'):
                before.clear()
            else:
                # Process each slice once. An earlier alarm cannot appear
                # in a later alarm's pre-onset window.
                start = 0
                full = False
                ordered = sorted(signals) if signals else [index]
                for i in ordered:
                    end = i + 1 if i != ordered[-1] else len(batch)
                    selection = before.steps(batch[start:end],results[start:end],i-start)
                    start = end
                    if alarm and i in signals and selection:
                        from .fire_onset import retain
                        with db.begin_nested():
                            outcome = retain(db,p,row,grant,signals[i],selection)
                        full |= outcome == 'full'
                        data['window_full'] = full
                        data['window_error'] = False
        except Exception as exc:
            before.clear()
            logger.warning('alarm image context unavailable (%s)',type(exc).__name__)
            data['window_full'] = False
            data['window_error'] = True
    if neighbors is not None:
        from .fire_neighbor import advance as advance_neighbors
        track = neighbors.pop('track', None)
        previous = neighbors.setdefault('previous',set())
        if (stable and rank_weak and not (others or cuts or requested_view or failed or view_break)
                and not (publish and not signals)):
            try:
                with db.begin_nested():
                    neighbors['track'] = advance_neighbors(
                        db,p,row,grant,track,batch,results,sequence,signals,data.get('sent'),previous)
            except Exception as exc:
                # The primary signal and its receipt survive a failed optional save.
                neighbors.pop('track',None)
                if track and not signals:
                    neighbors['track'] = dict(track,cursor=None)
                logger.warning('additional camera view unavailable (%s)',type(exc).__name__)
                item['quality'] = '另一处疑点画面未能保存，请调看摄像头。'
                audit(db,p,'industry.fire.neighbor.unavailable',row.id,
                      dict(receipt=data['receipt'], error=type(exc).__name__))
        previous.update(hashlib.sha256(jpeg).hexdigest() for (_,jpeg),outcome in zip(batch,results)
                        if outcome.get('alarm'))
    # Selected evidence can precede the last frame by several seconds. Keep
    # the receipt clock separate from the evidence and scheduler clocks.
    data['analyzed_through'] = batch[-1][0].isoformat()
    data['latest'] = item
    if (checking and relocking and sequence is not None and not available and not request
            and not item.get('signal') and not item.get('duplicate')
            and recheck.aligning(row.data,area_window,results)):
        checking = False
    if checking:
        # An optional operator receipt must not roll back an alarm.
        try:
            with db.begin_nested():
                reviewed = recheck.finish(db,p,row,grant,data,item,available,result.get('observation_issue'))
            data = reviewed
        except Exception as exc:
            logger.warning('Camera recheck receipt failed (%s)',type(exc).__name__)
            data = recheck.fail(data,'复查结果未保存，请重新复查。')
    data['plume'] = None if gap_after else plume
    # A replayed frame after a reconnect or a returning preview must not
    # silence the first new photo. Surviving peers keep their own clocks.
    if gap_after:
        data.pop('repeat_track', None)
        data.pop('last_temporal', None)
    data['alarm_interrupted'] = gap_after or not alarm or (
        (interrupted or bool(returning and not known)) and 'signal' not in item)
    # A sustained pan breaks location continuity on *every* batch. Only a
    # real read interruption re-arms that same view. A replay or an original
    # saved before the last clock gap must not spend the recovery.
    if cuts or row.data.get('issue') or data.get('recovery_alarm_pending'):
        last_cut = max(cuts, default=0)
        if any(i >= last_cut and results[i]['alarm'] and not results[i].get('signal_missing')
               for i in signals):
            data.pop('recovery_alarm_pending', None)
        else:
            data['recovery_alarm_pending'] = True
    if sequence is not None:
        deliveries = getattr(batch, 'deliveries', ())
        row.data = {**data, 'lease':row.data['lease'], 'segment_batch':sequence,
                    'received_through':(deliveries[-1] if deliveries else batch[-1][0]).isoformat()}
        return
    interruption = getattr(batch,'interruption',None)
    if interruption:
        data = break_track(data)
        data['latest'] = {**data['latest'],'incomplete':True}
        data['issue'] = '取图中断，已识别收到的画面'
        audit(db,p,'industry.video.interrupted',row.id,
              dict(stage='capture',error=interruption,processed=len(batch),receipt=data['receipt']))
        row.data = {**data,'stream_until':None}
        row.due = media_monitor.clock(db)+timedelta(seconds=5)
        return
    row.data = {**data,'stream_until':None}
    # A confirmed local review pattern may shorten the next wait. Budget
    # and grant checks still run independently for every capture.
    row.due = media_monitor.clock(db)+timedelta(seconds=5 if result.get('learned') else 10 if needs else 30)

def _blocked(p, identity, lease, stage, exc):
    from .fire_signal import failed_read
    reason = None
    if type(exc) is TimeoutError:
        reason = {'Processing queue full': 'capture_backlog', 'Smoke inference queue full': 'inference_backlog',
                  'Smoke worker deadline': 'model_timeout', 'Silent camera': 'no_frames'}.get(str(exc))
    with Session(engine()) as db, db.begin():
        row = scoped(db, Watch, identity, p, True)
        if not row.enabled or row.data.get('lease') != lease:
            read_closed(db, p, lease)
            return
        attempts = min(row.data.get('attempts', 0)+1, 6)
        at = media_monitor.clock(db)
        data, changes = failed_read(row.data, stage, exc, at)
        row.due = at+timedelta(seconds=min(300, 5*2**attempts))
        if isinstance(exc, ReadBudgetWait):
            issue = '等待读取间隔或可用次数'
            row.due = exc.retry_at
        elif reason in ('capture_backlog', 'inference_backlog', 'model_timeout'):
            issue = '画面识别超时，请调看其他机位'
        elif data.get('signal_outage', {}).get('missing') and stage == 'capture':
            issue = '未收到现场画面'
        else:
            issue = {'permissions':'请核对值守权限、监测来源及设备限制', 'capture':'未取到稳定画面，请检查通道',
                     'detect':'识别服务暂不可用', 'save':'未能保存本次结果，请检查监测设置'}[stage]
        row.data = {**recheck.fail(data, issue), 'lease': None, 'stream_until':None,
                    'requested': False, 'issue': issue, 'attempts': attempts}
        for change, details in changes:
            audit(db,p,'industry.video.signal.'+change,row.id,dict(grant=row.grant_id,**details))
        audit(db, p, 'industry.video.interrupted', row.id, dict(stage=stage, error=type(exc).__name__,
              **(dict(reason=reason) if reason else {}),
              **(dict(capture=row.data['capture']) if row.data.get('capture') and stage!='permissions' else {})))
    # Record the rejection site without logging raw gateway errors or camera URLs.
    trace = exc.__traceback__
    while trace and trace.tb_next:
        trace = trace.tb_next
    location = (trace.tb_frame.f_code.co_name, trace.tb_lineno) if trace else ('unknown', 0)
    logger.warning('Camera watch %s: %s (%s at %s:%s)', identity, stage, type(exc).__name__, *location)


def _shared_fleet(db, ready, node, capacity):
    """Discount only cameras currently served by another dedicated reader.

    This changes only the length of the reservation. Claims, authorized
    cameras, and the independent decoder stop time stay unchanged. Check
    again at each renewal so a dead peer or a waiting camera forces rotation.
    """
    peers = live_readers(db) - {node.lock}
    if not peers:
        return None
    at = media_monitor.clock(db)
    occupied = (Watch.data['reader_lock'].as_integer().in_(peers)
                & Watch.data['keep_open'].as_boolean().is_(True)
                & Watch.data['lease'].as_string().is_not(None)
                & Watch.data['receipt'].as_string().is_not(None)
                & (Watch.due > at)
                & (Watch.data['stream_until'].as_float() > at.timestamp()))
    # NULL includes a newly enabled or unclaimed camera. Count it as demand.
    return db.scalars(ready.where(occupied.is_not(True)).limit(capacity+1)).all()


def _duration(db,row,node=None, *, persistent=False):
    if not row.data.get('continuous'):
        return SECONDS
    cap = row.data['continuous_seconds']
    if type(cap) is not int or not SECONDS <= cap <= CONTINUOUS_SECONDS:
        raise HTTPException(409)
    capacity = settings().video_watch_readers
    # Count the same fleet this process can claim, including busy cameras
    # and later turns. A dedicated reader cannot take over another gateway
    # or model pair. The shared worker still counts the whole workspace.
    ready = select(Watch.id).filter_by(workspace_id=row.workspace_id,enabled=True)
    if node is not None:
        ready = node.filter(db, row.workspace_id, ready)
    fleet = db.scalars(ready.limit(capacity+1)).all()
    long_read = persistent and row.data.get('keep_open') is True and cap == CONTINUOUS_SECONDS
    if (len(fleet)>capacity and node is not None and long_read
            and row.data.get('reader_lock') == node.lock):
        fleet = _shared_fleet(db, ready, node, capacity) or fleet
    if len(fleet)>capacity:
        return SECONDS
    if node is not None and row.id not in fleet:
        raise HTTPException(409)
    if long_read:
        return cap
    cap = min(cap, STANDARD_SECONDS)
    if len(fleet)>_LONG_SEGMENT_LIMIT:
        # Only extend when all cameras fit. Leave time within a minute for
        # another reader to take over in case this process disappears.
        return min(_EXPANDED_SEGMENT_SECONDS,cap)
    return cap


class _YieldConnection(Exception):
    """Release the reader when the eligible fleet no longer fits."""


class _Connection:
    """A single immutable reservation with a short, independently enforced cut-off."""
    def __init__(self, p, identity, lease, receipt, node, until, hard, frontier, deadline):
        self.args = p, identity, lease, receipt, node
        self.until, self.hard = until, hard
        self.frontier, self.deadline = frontier, deadline

    @property
    def final(self):
        return self.frontier == self.until or self.deadline == self.hard

    def refresh(self):
        p, identity, lease, receipt, node = self.args
        if node and node.stopping.is_set():
            raise _YieldConnection()
        now_tick = time.monotonic()
        if now_tick >= self.deadline:
            raise TimeoutError('Camera read permit expired')
        if self.final or self.deadline - now_tick > SECONDS / 2:
            return self.deadline
        # Publish the next stop time under the original write locks before
        # telling the decoder. A rollback or a late commit cannot keep it open.
        with Session(engine()) as db, db.begin():
            row, _, _, _, _ = _authorized_read(db, p, identity, lease, receipt, node)
            if row.data.get('stream_until') != self.frontier.timestamp():
                raise HTTPException(409)
            if _duration(db, row, node, persistent=True) != CONTINUOUS_SECONDS:
                raise _YieldConnection()
            tick = time.monotonic()
            at = media_monitor.clock(db)
            if at >= self.frontier or tick >= self.deadline:
                raise TimeoutError('Camera read permit expired')
            frontier = min(self.until, at + timedelta(seconds=SECONDS))
            deadline = min(self.hard, tick + (frontier-at).total_seconds())
            if deadline < self.deadline or frontier < self.frontier:
                raise TimeoutError('Camera clock moved')
            row.data = {**row.data, 'stream_until':frontier.timestamp()}
            row.due = frontier+timedelta(seconds=30)
        if time.monotonic() >= self.deadline:
            raise TimeoutError('Camera read permit expired')
        self.deadline, self.frontier = deadline, frontier
        return deadline


def _review_skipped(batch, results, context, pins, validate, interval):
    """Count a busy section once, without counting skipped pairs as negatives."""
    from . import fire_adjacent, fire_interval
    plan = interval.plan(batch, results, context['threshold']) if interval else None
    try:
        stats = fire_adjacent.recover(batch, results, context, pins, validate, infer)
    except fire_adjacent.ReviewBusy:
        if plan:
            interval.release(plan)
        return {'busy': 1}
    if not plan or any(r['alarm'] for r in results):
        if plan:
            interval.release(plan)
        return stats

    extra = fire_interval.recover(plan, batch, results, context, pins, validate, infer)
    if extra.get('busy') and not extra.get('interval_checked'):
        interval.release(plan)
    return {**(stats or {}), **extra}


def watch_once(workspace, *, yield_at=None, node=None, review_lane=None, picture_mode=None, review_details=False):
    trial = settings().video_watch_detail_workspace
    if picture_mode is None and trial and workspace == str(trial):
        picture_mode, review_details = "same", True
    if review_details and picture_mode != "same":
        raise ValueError("Same-exposure capture required")
    if picture_mode not in (None, 'adaptive', 'high', 'same'):
        raise ValueError('Unknown picture mode')
    claim = _claim(workspace, node) if node else _claim(workspace)
    if not claim:
        return False
    p, identity, lease, extra = claim
    stage = 'permissions'
    try:
        with Session(engine(), expire_on_commit=False) as db, db.begin():
            # Match manual capture: budget before application/channel locks.
            # reserve() takes the same transaction lock again. Neither renewal
            # nor a batch write needs it.
            media_monitor.node_lock(db)
            row, grant, app, channel, gateway = _authorized_read(db, p, identity, lease, node=node)
            continuous = row.data.get('continuous',False)
            seconds = _duration(db,row,node,persistent=yield_at is not None and picture_mode is None)
            reservation = reserve(db, p, channel, gateway, 'automatic', seconds, 'watch:'+lease)
            receipt = reservation.id
            began = reservation.created_at
            until = began+timedelta(seconds=seconds)
            start = time.monotonic()
            at = media_monitor.clock(db)
            received = time.monotonic()
            if at >= min(row.due, until):
                raise TimeoutError('camera claim expired')
            deadline = start + min(seconds,(until-at).total_seconds())
            connection = None
            frontier = until
            if seconds > STANDARD_SECONDS:
                frontier = min(until, at+timedelta(seconds=SECONDS))
                connection = _Connection(p, identity, lease, receipt, node, until, deadline, frontier,
                                         min(deadline, start+(frontier-at).total_seconds()))
            if node:
                reservation.data = {**reservation.data, 'reader':node.identity}
            row.data = {**row.data, 'receipt': receipt, 'stream_until':frontier.timestamp(),
                        'connection_seconds':seconds,
                        'segment_batch':0,'repeat_track':None,'capture':None}
            row.due = frontier+timedelta(seconds=30)
            context = dict(scope_id=workspace, source_id=channel.id, view_id=row.data['proof'],
                           threshold=grant.data['threshold'])
            pins = row.data['models']
            area = fire_area_guard.read(db, row) if continuous else None

        def validate():
            with Session(engine()) as db, db.begin():
                _authorized_read(db, p, identity, lease, receipt, node, checking=True)

        # Bound the decoder using the start of the clock query. Anchor frame
        # receipts to its completion so network latency never adds read time.
        permit = ReadPermit(validate, deadline, at, received)
        stage = 'capture'
        if continuous:
            if yield_at is not None and deadline >= yield_at:
                with _lock:
                    _handoffs[threading.current_thread()] = deadline
            from .fire_media_clock import Capture, Timeline
            from . import fire_interval
            from .fire_onset import BeforeAlarm
            from .fire_watch_coverage import ContinuousRead
            coverage = ContinuousRead()
            timeline=Timeline()
            quality = None
            if picture_mode:
                from .fire_video_quality import Controller
                quality = Controller(picture_mode, deadline)
            neighbors = {}
            interval = (fire_interval.Review() if settings().video_watch_adjacent and
                        settings().video_watch_interval_review else None)
            before=BeforeAlarm() if row.data.get('retain_before') else None
            serial = 0
            context['_segment'] = dict(segment=digest([workspace,lease,receipt,context['view_id']]),batch=0)
            if area is not None:
                context['_segment']['area'] = area
            def score_section(batch):
                nonlocal serial,stage
                stage = 'detect'
                validate()
                context['_segment']['batch'] = serial+1
                context['_segment'].pop('area_checked', None)
                if isinstance(batch,Capture):
                    timeline.before(batch,context['_segment'])
                if before is not None and (not isinstance(batch,Capture) or timeline.broken):
                    before.clear()
                alternate = (dict(context, _segment=dict(context['_segment']))
                             if isinstance(batch,Capture) and (batch.adjacent or interval) and not timeline.broken
                             and settings().video_watch_adjacent else None)
                results = infer(batch,context,pins,validate)
                if isinstance(batch,Capture):
                    timeline.after(batch,results,context['_segment'])
                    if interval and timeline.broken:
                        interval.previous = None
                    if alternate:
                        try:
                            stats = _review_skipped(batch, results, alternate, pins, validate, interval)
                        except HTTPException:
                            raise
                        except Exception as exc:
                            validate()
                            logger.warning('camera lookback unavailable (%s)', type(exc).__name__)
                            stats = {'failed':1}
                        if stats:
                            counts = timeline.data.setdefault('adjacent', {})
                            for k,v in stats.items():
                                counts[k] = counts.get(k, 0)+v
                stage = 'save'
                with Session(engine(), expire_on_commit=review_lane is None) as db, db.begin():
                    row,grant,app,_,_ = _authorized_read(db,p,identity,lease,receipt,node)
                    if row.data.get('segment_batch') != serial:
                        raise HTTPException(409)
                    if connection:
                        end = row.data['stream_until']
                        if (any(stamp.timestamp() >= end for stamp, _ in batch)
                                or any(t.timestamp() >= end for t in getattr(batch, 'deliveries', ()))):
                            raise HTTPException(409)
                    supplement = _supplement(db,p,grant,row.data)
                    kwargs = {'before':before} if before is not None and isinstance(batch,Capture) and not timeline.broken else {}
                    if isinstance(batch,Capture) and not timeline.broken:
                        kwargs['neighbors'] = neighbors
                    else:
                        neighbors.clear()
                    detail_activation = None
                    if (review_details and not supplement and not row.data.get('requested')
                            and not recheck.pending(row.data) and not (row.data.get('sent') or {}).get('alarm')):
                        from .fire_notice import marker
                        detail_activation = marker(row, grant)
                    _post(db,p,row,grant,app,batch,results,supplement,sequence=serial+1,
                          area_window=context['_segment'],node=node,**kwargs)
                    if isinstance(batch,Capture):
                        # A failed counter must never abort an alarm. The next
                        # frame starts a new pair with the missed time uncovered.
                        try:
                            row.data = {**row.data, 'coverage': coverage.record(row.data, batch, results)}
                        except (KeyError, TypeError, ValueError, OverflowError):
                            coverage.reset()
                            logger.warning('Video coverage unavailable for this batch')
                        if coverage.unverified_ms:
                            timeline.data['unverified_ms'] = dict(coverage.unverified_ms)
                        row.data = {**row.data,'capture':dict(timeline.data,receipt=receipt)}
                    else:
                        coverage.reset()
                if (quality and context['threshold'] == .5 and isinstance(batch, Capture)
                        and not timeline.broken and not supplement):
                    try:
                        if quality.inspector:
                            from .industry_video_inference import inspect_detail
                            def evaluate(stamp, data):
                                return inspect_detail(stamp, data, context, pins, validate)
                            options = {}
                            if detail_activation:
                                from .fire_detail_review import prepare
                                options['save'] = prepare(p, identity, lease, receipt, node, detail_activation,
                                                          serial+1, deadline, quality.inspector)
                            quality.inspector.offer(batch, results, validate, evaluate, **options)
                        else:
                            quality.committed(results, received+(batch[-1][0]-at).total_seconds())
                    except Exception as exc:
                        logger.warning('Picture quality request unavailable (%s)', type(exc).__name__)
                # Only a committed hint can be reviewed. The primary reader never waits for its result.
                opening_still = (review_lane is not None and serial == 0 and len(results) == 1
                                 and results[0].get('media_clock') == {'pts_us':None, 'ordinal':1})
                if (review_lane is not None and isinstance(batch, Capture) and not supplement
                        and (not timeline.broken or opening_still)):
                    try:
                        review_lane.offer(row, grant, batch, results)
                    except Exception as exc:
                        logger.warning('Camera hint submission unavailable (%s)', type(exc).__name__)
                serial += 1
                stage = 'capture'
            def submit(batch):
                if (not batch or len(batch)>5 or any(not began <= stamp < until for stamp,_ in batch)
                        or any(not began <= stamp < until for stamp in getattr(batch, 'deliveries', ()))):
                    raise HTTPException(409)
                for section in timeline.sections(batch):
                    score_section(section)
            if picture_mode == 'same':
                from .fire_frame_detail import Inspector
                use_rgb = bool(review_details and trial and str(trial) == str(workspace)
                               and settings().video_watch_detail_lossless)
                quality.inspector = Inspector(deadline, quality.counts, lossless=use_rgb)
            yielded = False
            try:
                options = {'connection': connection} if connection else {'quality': quality} if quality else {}
                read_segment(gateway,channel,deadline,permit,submit,**options)
            except _YieldConnection:
                if not connection:
                    raise
                yielded = True
            finally:
                if quality and quality.inspector:
                    quality.inspector.close()
            with Session(engine()) as db, db.begin():
                row,_,_,_,_ = _authorized_read(db,p,identity,lease,receipt,node)
                if not serial and not yielded:
                    raise EOFError('Empty segment')
                if row.data.get('capture'):
                    if quality:
                        row.data = {**row.data, 'capture':dict(row.data['capture'], jpeg=dict(quality.counts))}
                    audit(db,p,'industry.video.captured',row.id,row.data['capture'])
                row.data = {**row.data,'lease':None,'stream_until':None,'plume':None,'repeat_track':None}
                row.due = media_monitor.clock(db)
            return True
        validate()
        batch = capture(gateway, channel, permit, deadline-time.monotonic())
        stage = 'detect'
        validate()
        results = infer(batch, context, pins, validate)
        stage = 'save'
        with Session(engine()) as db, db.begin():
            row, grant, app, _, _ = _authorized_read(db, p, identity, lease, receipt, node)
            _post(db, p, row, grant, app, batch, results, extra, node=node)
    except Exception as exc:
        _blocked(p, identity, lease, stage, exc)
    return True


def kick(workspace, *, once=False, node=None):
    """Keep capture independent of the job/alert loop, with finite, per-process concurrency."""
    try:
        if not node:
            from .fire_onset import expire
            with Session(engine()) as db, db.begin():
                expire(db,workspace)
    except Exception as exc:
        logger.error('Alarm photo cleanup: %s',type(exc).__name__)

    def run():
        try:
            # Drain already due work without waiting a full scheduler interval
            # per camera. Yield slots periodically for another workspace.
            yield_at = time.monotonic() + STANDARD_SECONDS - 5
            for i in range(1 if once else _MAX_TURNS):
                if node and node.stopping.is_set():
                    break
                check_at = None if once else (0 if i+1 == _MAX_TURNS else yield_at)
                if not watch_once(workspace, yield_at=check_at, **({'node':node} if node else {})) or time.monotonic() >= yield_at:
                    break
                if i+1 < _MAX_TURNS:
                    with _lock:
                        _handoffs.pop(threading.current_thread(), None)
        except Exception as exc:
            logger.error('Video scheduler: %s', type(exc).__name__)
        finally:
            with _lock:
                _handoffs.pop(threading.current_thread(), None)
                _running.pop(threading.current_thread(), None)

    readers = settings().video_watch_readers
    with Session(engine()) as db:
        # Existing leases occupy slots. Sleeping cameras do not need a thread
        # unless a located urgent task might require an early additional view.
        ready = select(Watch.id).filter_by(workspace_id=workspace, enabled=True)
        if node:
            ready = node.filter(db, workspace, ready)
        condition = _due(db) | Watch.id.in_(_urgent_candidates(workspace,ready))
        if not node:
            condition |= Watch.data['lease'].as_string().is_not(None)
        eligible = ready.where(condition)
        limit = len(db.scalars(eligible.limit(readers)).all())
    started = []
    with _lock:
        demand = limit if node else limit - list(_running.values()).count(workspace)
        capacity = min(demand, readers - len(_running))
        for _ in range(capacity):
            thread = threading.Thread(target=run, daemon=True, name='camera-watch')
            _running[thread] = workspace
            try:
                thread.start()
            except BaseException:
                _running.pop(thread, None)
                raise
            started.append(thread)
    return tuple(started)

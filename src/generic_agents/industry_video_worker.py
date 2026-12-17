"""Short camera leases. A stalled RTSP connection never blocks the alarm worker."""
from datetime import datetime, timedelta
import hashlib
import logging
import threading

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from .contracts import digest
from .db import engine
from .fire_visibility import visibility_status
from .industry_automation import IndustryAlarm, IndustryAutomation
from .industry_camera import coverage, task_point
from .industry_camera_reports import CameraReport, receive, _ACTION
from .industry_observation import IndustryObservationGrant
from .industry_preview import _ACTIVE
from .industry_task_models import IndustryTask
from .industry_video import SECONDS, IndustryVideoWatch as Watch, _bound, eligible, models, permission
from .industry_video_inference import capture, infer
from .industry_worker import _Authority, _authorized
from .models import (Audit, Capability, DomainInstance, MediaChannel, MediaGateway,
                     Observation, now, uid)
from .services import audit, scoped
from .video_read_boundary import guard, reserve, ReadBudgetWait

logger = logging.getLogger(__name__)
_lock = threading.Lock()
_running = {}
_MAX_CAMERAS = 4


def _waiting_supplements(data):
    pending = dict(data.get('supplement_wait') or {})
    legacy = data.get('retry_supplement') or {}
    if legacy.get('key'):
        pending.setdefault(legacy['key'], legacy.get('after', ''))
    at = now().isoformat()
    return {key: until for key, until in pending.items() if until > at}


def _supplement(db, p, grant, data):
    """Use the original signal, not subsequent readings from assisting cameras."""
    view = grant.data.get('camera_view')
    if not view:
        return None
    tasks = db.scalars(select(IndustryTask).where(
        IndustryTask.workspace_id == p.workspace_id, IndustryTask.app_id == grant.app_id,
        IndustryTask.release_id == grant.release_id, IndustryTask.urgent.is_(True),
        IndustryTask.subject == grant.data['subject'], IndustryTask.status.in_(['pending', 'in_progress']))
        .order_by(IndustryTask.created_at.desc()).limit(50))
    waiting = _waiting_supplements(data)
    for task in tasks:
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


def _authorized_read(db, p, identity, lease, receipt=None):
    row = scoped(db, Watch, identity, p)
    grant = scoped(db, IndustryObservationGrant, row.grant_id, p)
    instance = scoped(db, DomainInstance, grant.app_id, p, True)
    opt = db.scalar(select(IndustryAutomation).filter_by(workspace_id=p.workspace_id,
        app_id=grant.app_id, release_id=grant.release_id).with_for_update())
    db.refresh(grant, with_for_update=True)
    db.refresh(row, with_for_update=True)
    if (not opt or instance.status != _ACTIVE or instance.active_release_id != grant.release_id
            or not row.enabled or row.data.get('lease') != lease or row.actor_id != p.user_id
            or row.due <= now() or not _bound(row, grant, opt, models())):
        raise HTTPException(409)
    app = _authorized(db, p, instance, opt)
    if not eligible(db, p, app, grant):
        raise HTTPException(409)
    channel = scoped(db, MediaChannel, row.channel_id, p, True)
    gateway = scoped(db, MediaGateway, channel.gateway_id, p, True)
    proof = permission(db, p, app, grant, channel, gateway)
    if digest(proof) != row.data['proof']:
        raise HTTPException(409)
    if receipt and guard(db, p, receipt).data['receipt']['authority'] != proof:
        raise HTTPException(409)
    return row, grant, app, channel, gateway


def _claim(workspace):
    with Session(engine()) as db, db.begin():
        # The fast path selects a single due camera in PostgreSQL. Concurrent
        # readers lease different rows. Do not re-scan a whole fleet per frame.
        current = now()
        ready = select(Watch).where(Watch.workspace_id == workspace, Watch.enabled.is_(True))
        due = db.scalar(ready.where(Watch.due <= current).order_by(Watch.due, Watch.id)
            .limit(1).with_for_update(skip_locked=True))
        if due:
            candidates = (due,)
        else:
            pending = select(IndustryTask.subject).where(IndustryTask.workspace_id == workspace,
                IndustryTask.urgent.is_(True), IndustryTask.status.in_(['pending','in_progress']))
            candidates = db.scalars(ready.join(IndustryObservationGrant)
                .where(Watch.data['lease'].as_string().is_(None), Watch.data['issue'].as_string().is_(None),
                       IndustryObservationGrant.data['subject'].as_string().in_(pending))
                .order_by(Watch.due,Watch.id))
        for candidate in candidates:
            p = _Authority(workspace, candidate.actor_id)
            grant = scoped(db, IndustryObservationGrant, candidate.grant_id, p)
            row = candidate
            extra = _supplement(db, p, grant, row.data)
            if not due:
                if not extra:
                    continue
                row = db.scalar(ready.where(Watch.id == candidate.id)
                    .with_for_update(skip_locked=True).execution_options(populate_existing=True))
                if not row or row.data.get('lease') or row.data.get('issue'):
                    continue
                extra = _supplement(db, p, grant, row.data)
                if not extra:
                    continue
            token = uid()
            if row.data.get('lease'):
                # A worker died before committing this sample. Its outcome is unknown.
                row.data = {**row.data, 'plume': None, 'alarm_interrupted': True}
            row.data = {**row.data, 'lease': token}
            row.due = now() + timedelta(seconds=60)
            return p, row.id, token, extra


def _sequence(row, stamp, results, chosen, extra):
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
    return dict(origin=list(box), box=list(box), at=stamp.isoformat())


def _select_frame(db, p, batch, results, requested):
    """A replayed peak must never crowd out a fresh alarm in the same burst."""
    ranked = sorted(range(len(batch)), key=lambda i: (
        results[i]['alarm'], results[i]['follow_up'], bool(results[i].get('learned')),
        results[i]['smoke_probability'], i), reverse=True)
    first = ranked[0]
    if len(ranked) == 1 or not (requested or results[first]['alarm'] or results[first]['follow_up']):
        return first
    # Never trade a replayed alarm for a non-alarm or a review for a clear.
    tier = (results[first]['alarm'], results[first]['follow_up'])
    candidates = {i: hashlib.sha256(batch[i][1]).hexdigest() for i in ranked
                  if (results[i]['alarm'], results[i]['follow_up']) == tier}
    if len(set(candidates.values())) < 2:
        return first
    hashes = Audit.data['sha'].as_string()
    old = set(db.scalars(select(hashes).where(Audit.workspace_id == p.workspace_id,
        Audit.action == _ACTION, Audit.created_at >= now()-timedelta(days=1),
        hashes.in_(set(candidates.values())))))
    return next((i for i, sha in candidates.items() if sha not in old), first)


def _post(db, p, row, grant, app, batch, results, extra):
    from .evidence import save_evidence
    if extra and extra != _supplement(db, p, grant, row.data):
        raise HTTPException(409)
    from .fire_review import boost, register
    boost(db,row,grant,results)
    index = _select_frame(db, p, batch, results, extra or row.data.get('requested'))
    stamp, image = batch[index]
    result = results[index]
    sha = hashlib.sha256(image).hexdigest()
    data = {**row.data, 'lease': None, 'issue': None, 'attempts': 0, 'requested': False}
    alarm = result['smoke_probability'] >= grant.data['threshold']
    if alarm != result['alarm']:
        raise ValueError('threshold mismatch')
    needs = alarm or result['follow_up'] or result.get('learned') or result['category'] == 'weak'
    last = data.get('sent')
    plume = _sequence(row, stamp, results, result, extra) if alarm else None
    # The last published photo can predate a quiet interval. Keep it viewable
    # without treating a later alarm as a repeat, even without a usable box.
    interrupted = row.data.get('alarm_interrupted', bool(row.data.get('issue')) or
                               (row.data.get('latest') or {}).get('alarm') is False)
    new_plume = (plume or row.data.get('plume')) and not (plume or {}).get('last')
    restarted = alarm and (interrupted or new_plume)
    publish = restarted or extra or row.data.get('requested') or (needs and (
        not last or (alarm and not last['alarm']) or
        (stamp-datetime.fromisoformat(last['at'])).total_seconds() >= min(180, grant.data['max_age_seconds']*.8)))
    item = dict(at=stamp.isoformat(), count=len(batch), alarm=alarm, reason=result['reason'],
        score=result['smoke_probability'], category=result['category'],
        degraded=any(entry['secondary_score'] is None for entry in results))
    if publish:
        duplicate = db.scalar(select(Audit.id).where(Audit.workspace_id == p.workspace_id,
            Audit.action == _ACTION, Audit.created_at >= now()-timedelta(days=1),
            Audit.data['sha'].as_string() == sha).limit(1))
        if duplicate:
            item['duplicate'] = True
            plume = None
        else:
            photo = save_evidence(db, p, image, 'image/jpeg')
            body = CameraReport(source_id=grant.source_id, entity_id=grant.entity_id,
                extractor_id=grant.extractor_id, release_id=grant.release_id, observed_at=stamp,
                startup_mode='automatic', request_id=uid(), smoke_probability=item['score'],
                evidence_id=photo.id, sha256=sha)
            signal = receive(db, p, grant.app_id, body, worker_app=app)['id']
            continuity = None
            if plume:
                plume.setdefault('first', signal)
                continuity = dict(first=plume['first'], previous=plume.get('last'), version=row.version)
                plume['last'] = signal
            from .fire_notice import marker
            audit(db, p, 'industry.video.frame', signal, dict(endpoint=data['endpoint'], watch=row.id,
                **(dict(alarm_watch=marker(row,grant),alarm_grant=grant.id) if alarm else {}),
                continuity=continuity,
                category=result['category'], models=data['models'], receipt=data['receipt'],
                secondary=result['secondary_score'], box=result.get('follow_up_box'), reason=result['reason']))
            register(db,row,grant,signal,stamp,photo,result,extra)
            item['signal'] = signal
            data['sent'] = dict(at=stamp.isoformat(), alarm=alarm, signal=signal)
        if extra:
            waiting = _waiting_supplements(data)
            data.pop('retry_supplement', None)
            if duplicate:
                waiting[extra['key']] = (now()+timedelta(seconds=30)).isoformat()
            else:
                waiting.pop(extra['key'], None)
                data['covered'] = (data.get('covered', []) + [extra['key']])[-64:]
            data['supplement_wait'] = waiting
            data['supplement'] = dict(at=item['at'], basis=extra['reason'], task_id=extra['task_id'],
                                      duplicate=bool(duplicate))
    quality = next((r.get('observation_reason') for r in reversed(results) if r.get('needs_observation')), None)
    visibility = visibility_status(results)
    if visibility:
        item['visibility'] = visibility
        needs = True
    if result.get('learned'):
        item['review_revision']=result['model_revision']
    if result.get('compute_recovered'):
        item['processor_issue']='加速服务中断，本次由本机处理器完成识别。'
    if any(r.get('review_unavailable') for r in results):
        quality = '补查模型暂不可用，已沿用原识别规则。'
    if quality:
        item['quality'] = quality
        needs = True
    # An optional review sample must never change alert, recheck or upload
    # decisions. A savepoint contains storage errors without losing this read.
    if data.get('sampling') and not extra and not row.data.get('requested') and not alarm:
        from .fire_sampling import collect
        try:
            with db.begin_nested():
                collect(db, row, grant, batch, results)
            data['sample_error'] = False
        except Exception as exc:
            logger.warning('camera spot check failed (%s)', type(exc).__name__)
            data['sample_error'] = True
    data['latest'] = item
    data['plume'] = plume
    # A replayed frame after a reconnect must not silence the first new photo.
    data['alarm_interrupted'] = not alarm or (interrupted and 'signal' not in item)
    row.data = data
    # A confirmed local review pattern may shorten the next wait. Budget
    # and grant checks still run independently for every capture.
    row.due = now()+timedelta(seconds=5 if result.get('learned') else 10 if needs else 30)

def _blocked(p, identity, lease, stage, exc):
    with Session(engine()) as db, db.begin():
        row = scoped(db, Watch, identity, p, True)
        if not row.enabled or row.data.get('lease') != lease:
            return
        attempts = min(row.data.get('attempts', 0)+1, 6)
        row.due = now()+timedelta(seconds=min(300, 5*2**attempts))
        if isinstance(exc, ReadBudgetWait):
            issue = '等待读取间隔或可用次数'
            row.due = exc.retry_at
        else:
            issue = {'permissions':'请核对值守权限、监测来源及设备限制', 'capture':'未取到稳定画面，请检查通道',
                     'detect':'识别服务暂不可用', 'save':'未能保存本次结果，请检查监测设置'}[stage]
        row.data = {**row.data, 'lease': None, 'requested': False, 'issue': issue, 'attempts': attempts,
                    'plume': None, 'alarm_interrupted': True}
        audit(db, p, 'industry.video.interrupted', row.id, dict(stage=stage, error=type(exc).__name__))
    logger.warning('Camera watch %s: %s (%s)', identity, stage, type(exc).__name__)


def watch_once(workspace):
    claim = _claim(workspace)
    if not claim:
        return False
    p, identity, lease, extra = claim
    stage = 'permissions'
    try:
        with Session(engine(), expire_on_commit=False) as db, db.begin():
            row, grant, app, channel, gateway = _authorized_read(db, p, identity, lease)
            reservation = reserve(db, p, channel, gateway, 'automatic', SECONDS, 'watch:'+lease)
            receipt = reservation.id
            row.data = {**row.data, 'receipt': receipt}
            context = dict(scope_id=workspace, source_id=channel.id, view_id=row.data['proof'],
                           threshold=grant.data['threshold'])
            pins = row.data['models']

        def validate():
            with Session(engine()) as db, db.begin():
                _authorized_read(db, p, identity, lease, receipt)

        stage = 'capture'
        validate()
        batch = capture(gateway, channel, validate, SECONDS)
        stage = 'detect'
        validate()
        results = infer(batch, context, pins, validate)
        stage = 'save'
        with Session(engine()) as db, db.begin():
            row, grant, app, _, _ = _authorized_read(db, p, identity, lease, receipt)
            _post(db, p, row, grant, app, batch, results, extra)
    except Exception as exc:
        _blocked(p, identity, lease, stage, exc)
    return True


def kick(workspace, *, once=False):
    """Keep capture independent of the job/alert loop, with finite, per-process concurrency."""
    def run():
        try:
            # Drain already due work without waiting a full scheduler interval
            # per camera. Yield slots periodically for another workspace.
            for _ in range(1 if once else 8):
                if not watch_once(workspace):
                    break
        except Exception as exc:
            logger.error('Video scheduler: %s', type(exc).__name__)
        finally:
            with _lock:
                _running.pop(threading.current_thread(), None)

    with Session(engine()) as db:
        limit = len(db.scalars(select(Watch.id).filter_by(workspace_id=workspace, enabled=True)
                               .limit(_MAX_CAMERAS)).all())
    started = []
    with _lock:
        capacity = min(limit - list(_running.values()).count(workspace), _MAX_CAMERAS - len(_running))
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

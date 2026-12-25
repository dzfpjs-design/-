"""Explicit, revocable application authorizations for local fixed-camera sampling."""
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Response
from pydantic import Field, StrictBool
from sqlalchemy import Boolean, DateTime, ForeignKey, select
from sqlalchemy.orm import Mapped, aliased, mapped_column

from .contracts import Contract, digest
from .industry_automation import settings_for
from .industry_observation import IndustryObservationGrant, _checked_pins, _excluded, _grants, _recipients
from .industry_preview import load_app
from .industry_video_inference import runtime, _PINS
from . import fire_area_guard, fire_stream_recheck as recheck, fire_watch_coverage, fire_watch_history, media_monitor
from .models import (Base, Capability, Entity, MediaChannel, MediaGateway, Membership, Payload, Row, Scoped, User)
from .observation_integrity import CHECK_ERRORS
from .services import audit, require, scoped, validate_publication
from .setup_api import DB, P
from .video_read_boundary import authority, stop_read
from .video_reader_lease import live_readers

router = APIRouter(prefix='/api/industry-apps/{app_id}/video-watch')


def _recheck_delay(data,at):
    if not data.get('checked'):
        return 0
    wait = datetime.fromisoformat(data['checked'])+timedelta(seconds=10)-at
    return max(0,min(10000,(wait+timedelta(microseconds=999))//timedelta(milliseconds=1)))


SECONDS = 12
# Preserve the original signed 60-second mode. Source exclusion looks back
# over the longest ticket the server can issue, including a closing reader.
STANDARD_SECONDS = 60
CONTINUOUS_SECONDS = 900


class IndustryVideoWatch(Row, Scoped, Payload, Base):
    __tablename__ = 'industry_video_watches'
    grant_id: Mapped[str] = mapped_column(ForeignKey('industry_observation_grants.id'), unique=True)
    actor_id: Mapped[str] = mapped_column(ForeignKey('users.id'))
    channel_id: Mapped[str] = mapped_column(ForeignKey('media_channels.id'))
    due: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    enabled: Mapped[bool] = mapped_column(Boolean)


class IndustryVideoOrigin(Row, Scoped, Payload, Base):
    """Immutable geometry for one consenting activation. Never part of the overview."""
    __tablename__ = 'industry_video_origins'
    watch_id: Mapped[str] = mapped_column(ForeignKey('industry_video_watches.id', ondelete='CASCADE'),
                                         unique=True)


class Command(Contract):
    grant_id: UUID
    grant_version: int = Field(strict=True, gt=0)
    version: int = Field(strict=True, ge=0)
    channel_id: UUID | None = None
    monitoring_consent: str | None = Field(None, max_length=64)
    continuous: StrictBool = False
    keep_open: StrictBool = False
    retain_before: StrictBool = False
    duty_before: StrictBool = False
    action: Literal['start', 'stop', 'check']

def models():
    try:
        config = runtime()[2]
        return [config[k] for k in _PINS]
    except (ValueError, OSError):
        return []


def _camera_business(app, grant):
    if (not grant or not grant.bound or grant.data['source'] != 'camera'
            or grant.data['metric'] != 'smoke_probability'):
        return False
    targets = _recipients(app, grant.data)
    return any(b['key'] in targets and (b.get('sheet') or {}).get('code') == 'smoke'
               and b['key'] in app.get('coordination', {}) for b in app['businesses'])


def _camera_pipeline(source, extractor):
    execution = extractor.data['execution']
    return (source.data['execution']['adapter'] == 'upload'
            and source.data['specification'].get('source_type') == 'camera'
            and execution['adapter'] == 'builtin' and execution.get('handler') == 'numeric_rules')


_package = aliased(Capability)
_source = aliased(Capability)
_extractor = aliased(Capability)


def eligible(db, p, app, grant):
    """Recheck the owner, object and all three publications in one snapshot."""
    if not _camera_business(app, grant) or grant.workspace_id != p.workspace_id:
        return False
    owner = select(User.id).join(Membership, User.id == Membership.user_id).where(
        User.id == grant.actor_id, User.active.is_(True), Membership.workspace_id == p.workspace_id,
        Membership.role == 'admin')
    record = db.execute(select(Entity, _package, _source, _extractor)
        .select_from(Entity).join(_package, _package.id == Entity.schema_capability_id)
        .join(_source, _source.id == grant.source_id).join(_extractor, _extractor.id == grant.extractor_id)
        .where(Entity.id == grant.entity_id, Entity.workspace_id == p.workspace_id,
               _package.workspace_id == p.workspace_id, _source.workspace_id == p.workspace_id,
               _extractor.workspace_id == p.workspace_id, owner.exists())
        .execution_options(populate_existing=True)).one_or_none()
    if record is None:
        return False
    entity, package, source, extractor = record
    try:
        subject, pin = _checked_pins(entity, validate_publication(package, 'domain_package'),
                                     validate_publication(source, 'source'), validate_publication(extractor),
                                     grant.data['source'])
        return (subject == grant.data['subject'] and pin == grant.data['pin']
                and _camera_pipeline(source, extractor))
    except CHECK_ERRORS:
        return False


def _overview_grants(db, p, app, grants, watches):
    """Request-local display only. Start, capture, and evidence access recheck via eligible."""
    candidates = [g for g in grants if _camera_business(app, g)]
    active = [g for g in grants if g.id in watches and watches[g.id].enabled]
    if not candidates and not active:
        return set(), {}
    owners = set(db.scalars(select(User.id).join(Membership, User.id == Membership.user_id).where(
        User.id.in_({g.actor_id for g in candidates}), User.active.is_(True),
        Membership.workspace_id == p.workspace_id, Membership.role == 'admin')))
    entities = {e.id:e for e in db.scalars(select(Entity).where(
        Entity.workspace_id == p.workspace_id, Entity.id.in_({g.entity_id for g in candidates})))}
    ids = ({g.source_id for g in candidates + active} | {g.extractor_id for g in candidates}
           | {e.schema_capability_id for e in entities.values()})
    caps = {c.id:c for c in db.scalars(select(Capability).where(
        Capability.workspace_id == p.workspace_id, Capability.id.in_(ids)))}

    # Validate shared packages once per kind. An invalid grant must not obscure
    # another camera or reveal stale imagery of the affected camera.
    verified = {}

    def lookup(identity, kind=None):
        key = identity, kind
        if key not in verified:
            verified[key] = validate_publication(caps[identity], kind)
        return verified[key]

    approved = set()
    for grant in candidates:
        if grant.actor_id not in owners:
            continue
        try:
            entity = entities[grant.entity_id]
            package = lookup(entity.schema_capability_id, 'domain_package')
            source = lookup(grant.source_id, 'source')
            extractor = lookup(grant.extractor_id)
            subject, pin = _checked_pins(entity, package, source, extractor, grant.data['source'])
            if (subject == grant.data['subject'] and pin == grant.data['pin']
                    and _camera_pipeline(source, extractor)):
                approved.add(grant.id)
        except CHECK_ERRORS:
            continue
    return approved, caps


def _check_channel(channel, gateway):
    for origin in (channel.data, gateway.data):
        spec = origin.get('specification',{})
        if _excluded(origin) or (isinstance(spec,dict) and _excluded(spec)):
            raise HTTPException(409,'公开参考或回放通道不能用于现场值守。')
    if channel.status not in ('confirmed', 'validated'):
        raise HTTPException(409, '通道尚未确认。')


def _channel_proof(db, p, channel, gateway):
    _check_channel(channel, gateway)
    return authority(db, p, channel, gateway, 'automatic')


def _permit(app, grant, proof):
    if proof['scope'] == 'published_instance':
        names = {b['name'] for b in app['businesses'] if b['key'] in _recipients(app, grant.data)}
        if (proof['entity_id'] != grant.entity_id or proof['business_name'] not in names
                or (proof['max_read_seconds'] is not None and proof['max_read_seconds'] < SECONDS)):
            raise HTTPException(409, '所选通道的监测对象、业务或读取时长与本次值守不符。')
    return proof


def permission(db, p, app, grant, channel, gateway):
    return _permit(app, grant, _channel_proof(db, p, channel, gateway))


def _row(db, p, grant, lock=False):
    statement = select(IndustryVideoWatch).filter_by(workspace_id=p.workspace_id, grant_id=grant.id)
    return db.scalar(statement.with_for_update() if lock else statement)


def _allows_connection(proof):
    limit = proof.get('max_read_seconds', False)
    return limit is None or (type(limit) is int and limit >= CONTINUOUS_SECONDS)


def valid_segment_batch(watch, seconds, serial):
    # The decoder emits at most four primary frames per second. A timestamp
    # break may split a five-frame inference batch into five separate writes.
    return (type(seconds) is int and SECONDS <= seconds <= min(CONTINUOUS_SECONDS, watch.data['continuous_seconds'])
            and type(serial) is int and 1 <= serial <= seconds * 4)


def _consent(grant, proof, continuous=False, retain_before=False, duty_before=False, keep_open=False,
             *, fixed_area=True):
    # A standalone probe authorizes source validation only. Require the
    # administrator to approve this exact device for this released business.
    mode = ['continuous-v1',STANDARD_SECONDS] if continuous else 'monitor-v1'
    if keep_open:
        mode = ['persistent-camera-v1', CONTINUOUS_SECONDS, SECONDS]
    if retain_before:
        from .fire_onset import KEEP_DAYS, LIMIT, WATCH_LIMIT
        mode = ['before-alarm-v1',mode,LIMIT,KEEP_DAYS,WATCH_LIMIT]
    if duty_before:
        # Do not extend an existing storage-only authorization to the on-duty viewer.
        mode = ['active-alarm-readonly-v1',mode]
    if continuous and fixed_area:
        mode = ['fixed-view-until-stop-v1',mode]
    return digest([mode,grant.workspace_id,grant.release_id,grant.id,grant.version,proof])


def consent_matches(row, grant, proof):
    continuous = row.data.get('continuous', False)
    keep_open = row.data.get('keep_open', False)
    cap = row.data.get('continuous_seconds')
    if type(keep_open) is not bool:
        return False
    if keep_open:
        if not continuous or not _allows_connection(proof) or type(cap) is not int or cap != CONTINUOUS_SECONDS:
            return False
    elif continuous and (type(cap) is not int or not SECONDS <= cap <= STANDARD_SECONDS):
        return False
    retain = row.data.get('retain_before', False)
    duty = row.data.get('duty_before', False)
    return (type(continuous) is bool and row.data.get('proof') == digest(proof)
            and type(retain) is bool and (not retain or continuous)
            and type(duty) is bool and (not duty or retain)
            and row.data.get('monitoring_consent') == _consent(grant, proof, continuous, retain, duty, keep_open,
                                                              fixed_area=row.data.get('fixed_area') is True))


def _bound(row, grant, opt, pins):
    return (row and opt.enabled and pins and row.data.get('monitoring_consent') and row.data.get('grant') == grant.version
            and row.data.get('automation') == opt.revision and row.data.get('models') == pins)


def freshness(data,at):
    """Time of the last *processed* input. Claiming a lease is not a result."""
    stamp = data.get('analyzed_through') or data.get('received_through') or (data.get('latest') or {}).get('at')
    start = stamp or data.get('started_at')
    if not start:
        return None,True
    try:
        elapsed = at-datetime.fromisoformat(start)
        if elapsed<timedelta(0):
            return None,True
    except (TypeError,ValueError,OverflowError):
        return None,True
    return stamp,elapsed>timedelta(seconds=60)


@router.get('/smoke-review')
def smoke_review(app_id:str,p:P,db:DB,response:Response,frame_id:UUID|None=None):
    from .fire_hint_reporting import duty_review
    require(p,'admin')
    response.headers['Cache-Control']='private, no-store'
    return duty_review(db,p,load_app(db,p,app_id),frame_id)


@router.get('')
def overview(app_id: str, p: P, db: DB, response: Response, compact: bool = False,
             select_for: UUID | None = None, coverage_for: UUID | None = None):
    from . import fire_hints, fire_detail_review
    from .fire_notice import marker
    from .fire_review import _scope
    from .fire_sampling import pending_counts
    require(p, 'admin')
    response.headers['Cache-Control'] = 'no-store'
    app = load_app(db, p, app_id)
    opt = settings_for(db, app, p.workspace_id)
    pins = models()
    at = media_monitor.clock(db)
    readers = live_readers(db)
    devices = list(db.execute(select(MediaChannel, MediaGateway).join(
        MediaGateway, MediaGateway.id == MediaChannel.gateway_id).where(
        MediaChannel.workspace_id == p.workspace_id, MediaGateway.workspace_id == p.workspace_id,
        MediaChannel.status.in_(('confirmed', 'validated')), MediaGateway.status == 'ready')
        .order_by(MediaChannel.created_at)))
    channels = {c.id:(c,g) for c,g in devices}
    # Keep this snapshot strictly request-local. Starting or reading always checks again.
    proofs = {}
    grants = list(db.scalars(_grants(p,app).order_by(IndustryObservationGrant.created_at,
                                                   IndustryObservationGrant.id)))
    # Read concrete watch records only. An absent watch has no signed payload.
    watches = {w.grant_id:w for w in db.scalars(select(IndustryVideoWatch).where(
        IndustryVideoWatch.workspace_id==p.workspace_id,
        IndustryVideoWatch.grant_id.in_([g.id for g in grants])))}
    eligible_ids, sources = _overview_grants(db, p, app, grants, watches)
    on_demand = compact and len(grants)>12 and len(devices)>12
    occupied = {w.data.get('endpoint') for w in watches.values() if compact and w.enabled}
    rows,scopes,activations = [],{},{}
    for grant in grants:
        row = watches.get(grant.id)
        ok = grant.id in eligible_ids
        if not ok and not (row and row.enabled):
            continue
        choices, approved, in_use = [], False, False
        active = bool(row and row.enabled)
        deferred = bool(on_demand and not active and str(select_for)!=grant.id)
        if not ok or deferred:
            candidates = ()
        elif active:
            # An active watch cannot be rebound until stopped. A missing channel
            # must remain unapproved, never pick another device by name or order.
            candidates = (channels[row.channel_id],) if row.channel_id in channels else ()
        else:
            candidates = devices
        for channel, gateway in candidates:
            if channel.id not in proofs:
                try:
                    proofs[channel.id] = _channel_proof(db,p,channel,gateway)
                except HTTPException:
                    proofs[channel.id] = None
            if proofs[channel.id] is None:
                continue
            try:
                proof = _permit(app,grant,proofs[channel.id])
            except HTTPException:
                continue
            if not active and proof['source_key'] in occupied:
                in_use = True
                continue
            choices.append(dict(id=channel.id, name=channel.data['name'], gateway=gateway.data['name'],
                                monitoring_consent=_consent(grant,proof),
                                continuous_consent=_consent(grant,proof,True),
                                history_consent=_consent(grant,proof,True,True),
                                duty_consent=_consent(grant,proof,True,True,True),
                                continuous_seconds=min(STANDARD_SECONDS,proof['max_read_seconds'] or STANDARD_SECONDS)))
            if _allows_connection(proof):
                choices[-1]['keep_open'] = dict(seconds=CONTINUOUS_SECONDS,
                    continuous_consent=_consent(grant, proof, True, keep_open=True),
                    history_consent=_consent(grant, proof, True, True, keep_open=True),
                    duty_consent=_consent(grant, proof, True, True, True, keep_open=True))
            if row and row.channel_id == channel.id and consent_matches(row,grant,proof):
                approved = True
        current = bool(active and approved and _bound(row, grant, opt, pins))
        if current:
            scopes[grant.id] = _scope(row)
            activations[grant.id] = marker(row,grant)
        data = row.data if current else {}
        lost = bool(data.get('lease') and data.get('reader_lock') and data['reader_lock'] not in readers)
        due = row.due if current else None
        if lost:
            due = datetime.fromtimestamp(data.get('stream_until') or at.timestamp(),tz=at.tzinfo)
        review = recheck.status(data,at,lost)
        outage = data.get('signal_outage') or {}
        received, delayed = freshness(data,at) if current else (None,False)
        source = sources.get(grant.source_id)
        rows.append(dict(grant_id=grant.id, grant_version=grant.version, version=row.version if row else 0,
            subject=grant.data['subject'], name=source.data['description'][:120] if source else '来源不可用',
            **({'choose_channel':True} if deferred else {}),
            **({'all_in_use':True} if in_use and not choices else {}),
            channels=choices, channel_id=row.channel_id if row else None, active=active, current=current,
            continuous=bool(active and row.data.get('continuous')),
            retain_before=bool(current and data.get('retain_before')),
            duty_before=bool(current and data.get('duty_before')),
            window_error=bool(current and data.get('window_error')),
            window_full=bool(current and data.get('window_full')),
            continuous_seconds=row.data.get('continuous_seconds') if active else None,
            keep_open=bool(active and row.data.get('keep_open')),
            connection_seconds=data.get('connection_seconds') if not lost and data.get('lease')
                               and (data.get('stream_until') or 0) > at.timestamp() else None,
            streaming=bool(current and not lost and data.get('continuous') and data.get('lease')
                           and data.get('stream_until') and data['stream_until'] > at.timestamp()),
            threshold=grant.data.get('threshold'), has_view=bool(grant.data.get('camera_view')),
            area_check=fire_area_guard.status(data),
            coverage=fire_watch_history.summary(db, row, fire_watch_coverage.summary(
                data, at, history=grant.id == str(coverage_for))),
            review_scope=scopes.get(grant.id),requested=review['state']=='pending' if review else bool(data.get('requested')),
            recheck=review, recheck_wait_ms=_recheck_delay(data,at),
            latest=data.get('latest'), frame=_display_frame(data), supplement=data.get('supplement'),
            signal_lost_since=outage.get('since') if outage.get('missing') else None,
            issue='视频中断，等待重新连接' if lost else data.get('issue'),
            due=due, last_received=received, overdue=delayed or bool(current and at-due>timedelta(seconds=60)),
            reading=bool(current and not lost and data.get('lease') and row.due>at)))
    pending=pending_counts(db,p.workspace_id,scopes.values())
    leads=fire_hints.pending_counts(db,p.workspace_id,scopes.values())
    priority=fire_hints.wide_positions(db,p.workspace_id,
        {scopes[g.id]:(watches[g.id],g) for g in grants if scopes.get(g.id) in leads},at)
    details=fire_detail_review.pending(db,p.workspace_id,activations.values())
    for item in rows:
        if item['grant_id'] in activations:
            item['review_activation'] = activations[item['grant_id']]
        item['pending_detail']=details.get(activations.get(item['grant_id']),0)
        item['pending_spot']=pending.get(scopes.get(item['grant_id']),0)
        item['pending_hints']=leads.get(scopes.get(item['grant_id']),0)
        if jump := priority.get(scopes.get(item['grant_id'])):
            item['wide_hint'] = jump
    return dict(rows=rows, ready=bool(pins), enabled=opt.enabled)


@router.put('')
def change(app_id: str, body: Command, p: P, db: DB):
    from .media_monitor import node_lock
    require(p, 'admin')
    if body.action == 'start':
        # Manual capture and supplement approval take the budget lock first.
        # A stop must never queue behind an unrelated budget decision.
        node_lock(db)
    app = load_app(db, p, app_id, for_write=body.action != 'stop')
    if body.action == 'stop':
        from .setup_content_review import _lock_actor
        _lock_actor(db, p)
    # Commands serialize against edits and revocations, but never change
    # the grant key. PostgreSQL FOR NO KEY UPDATE also permits a reader
    # holding the watch to finish its FK check while stop waits for it.
    grant = db.scalar(_grants(p, app).filter_by(id=str(body.grant_id)).with_for_update(key_share=True))
    if not grant or grant.version != body.grant_version:
        raise HTTPException(409, '监测来源已变化，请刷新。')
    row = _row(db, p, grant, lock=True)
    if (row.version if row else 0) != body.version:
        raise HTTPException(409, '值守安排已变化，请刷新。')
    if ((body.continuous and body.action != 'start') or (body.retain_before and not body.continuous)
            or (body.keep_open and not body.continuous)
            or (body.duty_before and not body.retain_before)):
        raise HTTPException(409, '请重新选择值守方式。')
    live_check = False
    if body.action == 'start':
        opt = settings_for(db, app, p.workspace_id)
        pins = models()
        if not opt.enabled or not pins or not eligible(db, p, app, grant) or (row and row.enabled):
            raise HTTPException(409, '请核对办理设置、监测来源和识别服务。')
        device = scoped(db, MediaChannel, str(body.channel_id), p, True)
        gateway = scoped(db, MediaGateway, device.gateway_id, p, True)
        proof = permission(db, p, app, grant, device, gateway)
        if body.keep_open and not _allows_connection(proof):
            raise HTTPException(409, '该通道的读取时长受限，请使用分段值守。')
        if body.monitoring_consent != _consent(grant, proof, body.continuous, body.retain_before,
                                               body.duty_before, body.keep_open):
            raise HTTPException(409, '请核对视频通道，确认授权本次业务值守。')
        used = db.scalar(select(IndustryVideoWatch.id).join(IndustryObservationGrant)
            .where(IndustryVideoWatch.workspace_id == p.workspace_id, IndustryVideoWatch.enabled.is_(True),
                   IndustryObservationGrant.release_id == app['release_id'],
                   IndustryVideoWatch.data['endpoint'].as_string() == proof['source_key']))
        if used:
            raise HTTPException(409, '此视频通道已在值守，请勿重复绑定。')
        previous = row.data if row else None
        if not row:
            row = IndustryVideoWatch(workspace_id=p.workspace_id, grant_id=grant.id, version=0)
            db.add(row)
        row.actor_id, row.channel_id, row.enabled = p.user_id, device.id, True
        row.data = dict(grant=grant.version, activation=row.version+1, automation=opt.revision, proof=digest(proof),
                        endpoint=proof['source_key'], models=pins, monitoring_consent=body.monitoring_consent,
                        continuous=body.continuous, fixed_area=body.continuous,
                        retain_before=body.retain_before, duty_before=body.duty_before,
                        keep_open=body.keep_open,
                        continuous_seconds=CONTINUOUS_SECONDS if body.keep_open else
                        min(STANDARD_SECONDS,proof['max_read_seconds'] or STANDARD_SECONDS)
                        if body.continuous else None)
        fire_watch_history.carry(row, previous)
    elif not row or not row.enabled:
        raise HTTPException(409, '当前没有值守任务。')
    elif body.action == 'stop':
        from .fire_review import stop_learning
        from .fire_onset import expire
        if row.data.get('retain_before'):
            expire(db,p.workspace_id,stop=row.id)
        stop_learning(db,row)
        stop_read(db,row)
        row.enabled = False
        row.data = {**row.data, 'lease': None, 'sampling': None, 'stream_until': None,
                    'requested':False, 'recheck':None}
        fire_area_guard.discard(db, row)
    else:
        at = media_monitor.clock(db)
        data = row.data
        streaming = (data.get('stream_until') or 0) > at.timestamp()
        live_check = bool(data.get('continuous') and data.get('lease') and streaming
                          and row.due > at and data.get('receipt'))
        if data.get('lease') and (row.due > at or streaming) and not live_check:
            raise HTTPException(409, '正在读取画面，请稍候。')
        pending = recheck.status(data,at)
        if (pending['state']=='pending' if pending else data.get('requested')):
            raise HTTPException(409, '已安排复查，请稍候。')
        if _recheck_delay(data,at):
            raise HTTPException(409, '复查间隔未到，请稍候。')
        channel = scoped(db, MediaChannel, row.channel_id, p, True)
        proof = permission(db,p,app,grant,channel,scoped(db, MediaGateway, channel.gateway_id, p, True))
        if (not _bound(row,grant,settings_for(db,app,p.workspace_id),models())
                or not eligible(db,p,app,grant) or not consent_matches(row,grant,proof)
                or (live_check and data.get('reader_lock') and data['reader_lock'] not in live_readers(db))):
            raise HTTPException(409, '值守已变化，请刷新后重试。')
        row.data = recheck.begin(data,at)
        if not live_check:
            row.data = {**row.data, 'requested': True, 'lease': None}
    if not live_check:
        row.version += 1
        with db.no_autoflush:
            row.due = media_monitor.clock(db)
            if body.action=='start':
                row.data = {**row.data,'started_at':row.due.isoformat()}
                if body.continuous:
                    row.data = {**row.data, 'coverage': fire_watch_coverage.begin(row.data, row.due)}
    # Preserve de-identified daily totals for the completed authorization.
    closed = fire_watch_coverage.summary(row.data, row.due, history=True) if body.action == 'stop' else None
    db.flush()
    details = dict(channel=row.channel_id, grant=grant.id, revision=row.version,
                   keep_open=row.data.get('keep_open', False),
                   consent=body.monitoring_consent, continuous=row.data.get('continuous', False),
                   retain_before=row.data.get('retain_before', False), duty_before=row.data.get('duty_before',False))
    if closed:
        fire_watch_history.close(db, p, row, {**details, 'coverage': closed})
    else:
        audit(db, p, 'industry.video.'+body.action, row.id, details)
    db.commit()
    return {'ok': True}

def _display_frame(data):
    retained = data.get('sent')
    review = data.get('review_photo')
    latest = data.get('latest') or {}
    if review and (not latest.get('alarm') or latest.get('signal') == review.get('signal')):
        return review
    return {k:v for k,v in retained.items() if k not in ('isolated_hint','repeated_hint','needs_detail')} if retained else None


@router.get('/{grant_id}/frame/{signal_id}')
def preview(app_id: str, grant_id: str, signal_id: str, p: P, db: DB):
    from .models import Audit, Observation
    from .industry_camera_reports import _ACTION, _photo
    require(p, 'admin')
    app = load_app(db, p, app_id)
    grant = db.scalar(_grants(p, app).filter_by(id=grant_id))
    if eligible(db, p, app, grant):
        row = _row(db, p, grant)
        opt = settings_for(db, app, p.workspace_id)
        if (_bound(row, grant, opt, models()) and row.enabled
                and ((_display_frame(row.data) or {}).get('signal') == signal_id
                     or recheck.retained(db,row,grant,signal_id))):
            channel = scoped(db, MediaChannel, row.channel_id, p)
            proof = permission(db, p, app, grant, channel, scoped(db, MediaGateway, channel.gateway_id, p))
            obs = scoped(db, Observation, signal_id, p)
            rec = db.scalar(select(Audit).filter_by(workspace_id=p.workspace_id, action=_ACTION, object_id=signal_id))
            if (consent_matches(row, grant, proof) and rec and rec.data['app'] == app_id
                    and rec.data['release'] == grant.release_id and obs.source_id == grant.source_id
                    and rec.data['input_hash'] == obs.data['input_hash']):
                photo, raw = _photo(db, p, rec.data['image'], rec.data['sha'])
                return Response(raw, media_type=photo.media_type, headers={
                    'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff'})
    raise HTTPException(404, '画面已更新或读取权限已变化。')

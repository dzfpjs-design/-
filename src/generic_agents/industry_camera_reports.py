"""An authorized camera gateway pairs its reported score with a workspace image.

The numeric rule only consumes the reported score. The photo is for human
verification and never becomes a model input or a cloud permission.
"""
from datetime import timedelta, timezone
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import HTTPException, Response
from pydantic import AwareDatetime, Field
from sqlalchemy import select, text

from .contracts import Contract, ObservationCreate, digest
from .evidence import evidence_bytes
from .industry_observation import _evaluate, _excluded, _grants, _recipients, _valid
from .industry_preview import load_app
from .map_access import require_evidence
from .models import Audit, Observation, now
from .services import audit, published, require, scoped

_ACTION = 'industry.camera.report'


class CameraReport(Contract):
    release_id: UUID
    source_id: UUID
    entity_id: UUID
    extractor_id: UUID
    evidence_id: UUID
    sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    observed_at: AwareDatetime
    startup_mode: Literal['automatic','manual']
    smoke_probability: float = Field(strict=True, ge=0, le=1, allow_inf_nan=False)
    request_id: UUID


def _photo(db, p, identity, sha):
    require_evidence(db, p, identity)
    photo, content = evidence_bytes(db, p, identity)
    if (photo.media_type not in ('image/jpeg', 'image/png') or photo.data.get('modality') != 'image'
            or photo.sha256 != sha or _excluded(photo.data)):
        raise HTTPException(409, '请核对摄像头原图和文件摘要。')
    return photo, content


def receive(db, p, app_id, body, *, worker_app=None):
    from .api import ingest_observation_record
    require(p, 'admin', 'operator')
    app = worker_app or load_app(db, p, app_id, for_write=True)
    if app['id'] != app_id:
        raise HTTPException(409, '请核对应用。')
    key = {name:str(getattr(body, name)) for name in ('source_id','entity_id','extractor_id')}
    grant = db.scalar(_grants(p, app).filter_by(**key).with_for_update())
    if (str(body.release_id) != app['release_id'] or not grant or not _valid(db, p, grant)
            or grant.data['source'] != 'camera' or grant.data['metric'] != 'smoke_probability'
            or not _recipients(app, grant.data)):
        raise HTTPException(409, '请核对摄像头和烟雾识别授权。')
    source = published(db, p, key['source_id'], 'source')
    model = published(db, p, key['extractor_id'])
    if (source.data['execution']['adapter'] != 'upload' or source.data['specification'].get('source_type') != 'camera'
            or model.data['execution'].get('adapter') != 'builtin'
            or model.data['execution'].get('handler') != 'numeric_rules'):
        raise HTTPException(422, '此来源未配置摄像头分值接收。')
    photo, _ = _photo(db, p, str(body.evidence_id), body.sha256)
    if photo.data.get('uploaded_by') != p.user_id:
        raise HTTPException(403, '请提交本账号上传的原图。')
    stamp = body.observed_at.astimezone(timezone.utc)
    if stamp < grant.enabled_at or stamp > now():
        raise HTTPException(422, '请核对拍摄时间与授权时间。')
    # Different source registrations may point to the very same frame.
    # Serialize byte-identical uploads across grants before accepting a vote.
    lock = digest({'camera': body.sha256, 'workspace': p.workspace_id})
    db.execute(text('SELECT pg_advisory_xact_lock(:key)'), {'key':int(lock[:15], 16)})
    key_id = 'frame-'+str(body.request_id)
    signature = digest(body.model_dump(mode='json'))
    existing = db.scalar(select(Observation).filter_by(workspace_id=p.workspace_id,
        source_id=key['source_id'], source_record_id=key_id, processing_version='1.0.0'))
    if existing:
        prior = db.scalar(select(Audit).filter_by(workspace_id=p.workspace_id, action=_ACTION, object_id=existing.id))
        if (not prior or prior.actor_id != p.user_id or prior.data['app'] != app_id or
                prior.data['signature'] != signature or prior.data['input_hash'] != existing.data['input_hash']):
            raise HTTPException(409, '同一次上报的内容已变化，请核对原记录。')
        return {'id':existing.id}
    # 24 hours is the longest supported observation lifetime. A byte-for-byte
    # duplicate with a different request number cannot be a new viewing angle.
    duplicate = db.scalar(select(Audit.id).where(Audit.workspace_id == p.workspace_id,
        Audit.action == _ACTION, Audit.created_at >= now() - timedelta(days=1),
        Audit.data['sha'].as_string() == body.sha256).limit(1))
    if duplicate:
        raise HTTPException(409, '该画面已上报，请按原上报记录核对。')
    if stamp < now() - timedelta(seconds=grant.data['max_age_seconds']):
        raise HTTPException(422, '画面已超出监测有效期。')
    tz = ZoneInfo(source.data['specification'].get('timezone','UTC'))
    command = ObservationCreate(**key, source_record_id=key_id, observed_at=stamp.isoformat(),
        business_day=stamp.astimezone(tz).date().isoformat(), startup_mode=body.startup_mode,
        attributes={'smoke_probability':body.smoke_probability})
    saved = ingest_observation_record(command, p, db, commit=False)
    obs = scoped(db, Observation, saved['id'], p)
    # Schedule a fresh, authorized camera report without issuing any of the
    # watch-only receipts used for delayed delivery or continuous tracking.
    priority = worker_app is None and _evaluate(grant.data, command.attributes)[0] == 'alarm'
    audit(db, p, _ACTION, obs.id, dict(app=app_id, release=app['release_id'], signature=signature,
        **({'priority_alarm': True} if priority else {}),
        input_hash=obs.data['input_hash'], image=photo.id, sha=photo.sha256))
    if worker_app is None:
        db.commit()
    return {'id':obs.id}


def mark_missing(db, p, readings, *, alarms_only):
    """Reapply the condition of each original frame, never the camera's latest state."""
    ids = {r['observation_id'] for r in readings if r['source'] == 'camera'}
    if not ids:
        return
    missing, changed = set(), set()
    lost = Audit.data['signal_missing'].as_boolean().is_(True)
    shifted = Audit.data['view_changed'].as_boolean().is_(True)
    for identity, is_lost in db.execute(select(Audit.object_id, lost).where(
        Audit.workspace_id == p.workspace_id, Audit.action == 'industry.video.frame',
        Audit.object_id.in_(ids), lost | shifted)):
        (missing if is_lost else changed).add(identity)
    for item in readings:
        if item['observation_id'] in missing:
            item.update(signal_missing=True, summary='摄像头：报警时未收到现场画面')
            if not alarms_only:
                item.update(verdict='unknown', coverage='unknown', basis=None, metric_ok=False)
        elif item['observation_id'] in changed:
            item.update(view_changed=True, coverage='unknown', basis='原监测背景无法确认，请调看其他机位。')
            if item['verdict'] == 'alarm':
                item['summary'] += '，原监测背景无法确认'
            else:
                item.update(verdict='unknown', summary='摄像头：原监测背景无法确认，不能排除异常')


def references(db, p, row, readings):
    ids = {r['observation_id']:r for r in readings if r['source']=='camera'}
    if not ids:
        return {}
    try:
        require_evidence(db, p, None)
    except HTTPException as error:
        if error.status_code == 403:
            return {}
        raise
    result = {}
    for receipt in db.scalars(select(Audit).where(Audit.workspace_id==p.workspace_id,
            Audit.action==_ACTION, Audit.object_id.in_(ids))):
        value = receipt.data
        if (value['app']==row.app_id and value['release']==row.release_id and
                value['input_hash']==ids[receipt.object_id]['input_hash']):
            result[receipt.object_id]=value
    if result:
        for finding in db.scalars(select(Audit).filter_by(workspace_id=p.workspace_id,
                action='industry.video.frame').where(Audit.object_id.in_(result))):
            key = finding.object_id
            result[key] = {**result[key], 'assessment': finding.data.get('reason'),
                           'signal_missing': finding.data.get('signal_missing') is True}
    return result


def frame(db, p, app, row, identity):
    from .industry_incident_evidence import _check
    from .industry_incidents import is_smoke
    if is_smoke(app, row.business_key):
        _, readings, _ = _check(db, p, app, row)
        value = references(db, p, row, readings).get(identity)
        if not value:
            from .fire_notice import history
            value = references(db,p,row,history(db,p,app,row,identity)).get(identity)
        if value:
            photo, content = _photo(db, p, value['image'], value['sha'])
            return Response(content, media_type=photo.media_type, headers={
                'X-Content-Type-Options':'nosniff', 'Cache-Control':'private, no-store',
                'Content-Security-Policy':"default-src 'none'"})
    raise HTTPException(404, '该警情没有这张可用的画面。')

"""An authorized camera gateway pairs its reported score with a workspace image.

The numeric rule only consumes the reported score. The photo is for human
verification and never becomes a model input or a cloud permission.
"""
from datetime import datetime, timedelta, timezone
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


def _signature(body):
    # The same instant may be encoded as local time on the first request
    # and UTC on a retry after a gateway restart.
    canonical = body.model_copy(update={'observed_at': body.observed_at.astimezone(timezone.utc)})
    return digest(canonical.model_dump(mode='json'))


def _gateway_marker(grant, automation, actor_id, obs, receipt):
    """Bind an on-time submission to the exact permissions in force at intake."""
    return digest(['camera-intake-v1', grant.workspace_id, grant.app_id, grant.release_id,
                   grant.id, grant.version, grant.data, automation.id, automation.revision,
                   actor_id, obs.id, obs.source_record_id, obs.data['input_hash'],
                   obs.observed_at.astimezone(timezone.utc).isoformat(),
                   obs.created_at.astimezone(timezone.utc).isoformat(),
                   receipt['signature'], receipt['image'], receipt['sha']])


def gateway_authorized(db, p, app, grant, obs, receipt):
    """Revalidate a delayed direct upload, never confer watch or camera-control rights."""
    from .industry_automation import settings_for
    from .models import Membership, User
    from .security import Principal
    data = receipt.data
    opt = settings_for(db, app, p.workspace_id)
    if (not opt.enabled or data.get('gateway_upload') is not True or data.get('priority_alarm') is not True
            or receipt.actor_id != obs.data.get('submitted_by')
            or data.get('gateway_grant') != grant.id or data.get('app') != app['id']
            or data.get('release') != app['release_id'] or data.get('input_hash') != obs.data['input_hash']
            or data.get('gateway_marker') != _gateway_marker(grant, opt, receipt.actor_id, obs, data)):
        return False
    role = db.scalar(select(Membership.role).join(User, User.id == Membership.user_id).where(
        User.id == receipt.actor_id, User.active.is_(True), Membership.workspace_id == p.workspace_id))
    if role not in ('admin', 'operator'):
        return False
    # Do not borrow the worker's administrator rights for the original uploader.
    actor = Principal(user_id=receipt.actor_id, workspace_id=p.workspace_id, role=role, session_id='')
    photo, _ = _photo(db, actor, data['image'], data['sha'])
    return photo.data.get('uploaded_by') == receipt.actor_id


def lock_photos(db, p, hashes, *, wait=True):
    # The watch may publish several photos in a single transaction. Acquire
    # the same per-workspace locks in a fixed order across camera grants.
    for sha in sorted(set(hashes)):
        lock = digest({'camera': sha, 'workspace': p.workspace_id})
        params = {'key':int(lock[:15], 16)}
        if wait:
            db.execute(text('SELECT pg_advisory_xact_lock(:key)'), params)
        elif not db.scalar(text('SELECT pg_try_advisory_xact_lock(:key)'), params):
            # Optional later images must not wait while a primary alarm holds a lock.
            return False
    return True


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
    lock_photos(db, p, [body.sha256])
    key_id = 'frame-'+str(body.request_id)
    signature = _signature(body)
    existing = db.scalar(select(Observation).filter_by(workspace_id=p.workspace_id,
        source_id=key['source_id'], source_record_id=key_id, processing_version='1.0.0'))
    if existing:
        prior = db.scalar(select(Audit).filter_by(workspace_id=p.workspace_id, action=_ACTION, object_id=existing.id))
        if (not prior or prior.actor_id != p.user_id or prior.data['app'] != app_id or
                prior.data['signature'] not in (signature, digest(body.model_dump(mode='json')))
                or prior.data['input_hash'] != existing.data['input_hash']):
            raise HTTPException(409, '同一次上报的内容已变化，请核对原记录。')
        return {'id':existing.id}
    # 24 hours is the longest supported observation lifetime. A byte-for-byte
    # duplicate with a different request number cannot be a new viewing angle.
    duplicate = db.scalar(select(Audit.id).where(Audit.workspace_id == p.workspace_id,
        Audit.action == _ACTION, Audit.created_at >= now() - timedelta(days=1),
        Audit.data['sha'].as_string() == body.sha256).limit(1))
    if duplicate:
        raise HTTPException(409, '该画面已上报，请按原上报记录核对。')
    lifetime = timedelta(seconds=grant.data['max_age_seconds'])
    started = now()
    if stamp < started - lifetime:
        raise HTTPException(422, '画面已超出监测有效期。')
    tz = ZoneInfo(source.data['specification'].get('timezone','UTC'))
    command = ObservationCreate(**key, source_record_id=key_id, observed_at=stamp.isoformat(),
        business_day=stamp.astimezone(tz).date().isoformat(), startup_mode=body.startup_mode,
        attributes={'smoke_probability':body.smoke_probability})
    saved = ingest_observation_record(command, p, db, commit=False)
    obs = scoped(db, Observation, saved['id'], p)
    if worker_app is None:
        # A concurrent generic upload may have won the observation key. Do
        # not add camera provenance to its record or accept a stale receipt.
        if obs.created_at < started or obs.data.get('submitted_by') != p.user_id:
            raise HTTPException(409, '上报编号已占用，请核对原记录。')
        if obs.created_at - stamp > lifetime:
            raise HTTPException(422, '画面已超出监测有效期。')
    # Schedule a fresh, authorized camera report without issuing any of the
    # watch-only receipts used for delayed delivery or continuous tracking.
    priority = worker_app is None and _evaluate(grant.data, command.attributes)[0] == 'alarm'
    receipt = dict(app=app_id, release=app['release_id'], signature=signature,
                   input_hash=obs.data['input_hash'], image=photo.id, sha=photo.sha256)
    if worker_app is None:
        receipt['gateway_upload'] = True
    if priority:
        receipt['priority_alarm'] = True
        if body.startup_mode == 'automatic':
            from .industry_automation import settings_for
            opt = settings_for(db, app, p.workspace_id)
            if opt.enabled:
                receipt.update(gateway_grant=grant.id,
                               gateway_marker=_gateway_marker(grant, opt, p.user_id, obs, receipt))
    audit(db, p, _ACTION, obs.id, receipt)
    if worker_app is None:
        db.commit()
    return {'id':obs.id}


def mark_missing(db, p, readings, *, alarms_only, incident=None):
    """Reapply the condition of each original frame, never the camera's latest state."""
    from .fire_visibility import ISSUE_TEXT
    ids = {r['observation_id'] for r in readings if r['source'] == 'camera'}
    if not ids:
        return
    missing, changed, unverified, limited, requests = set(), set(), set(), {}, {}
    lost = Audit.data['signal_missing'].as_boolean().is_(True)
    shifted = Audit.data['view_changed'].as_boolean().is_(True)
    issue = Audit.data['picture_issue'].as_string()
    pending = Audit.data['view_unverified'].as_boolean().is_(True) | (issue=='unconfirmed')
    target = Audit.data['supplement_task'].as_string()
    for identity, is_lost, moved, uncertain, problem, task, revision in db.execute(select(
        Audit.object_id, lost, shifted, pending, issue, target, Audit.data['supplement_key'].as_string()).where(
        Audit.workspace_id == p.workspace_id, Audit.action == 'industry.video.frame',
        Audit.object_id.in_(ids), lost | shifted | pending | issue.is_not(None) | target.is_not(None))):
        if uncertain:
            unverified.add(identity)
        if task and not uncertain and (alarms_only or not (is_lost or moved or problem)):
            requests[identity] = (task,revision)
        if is_lost:
            missing.add(identity)
        elif moved:
            changed.add(identity)
        elif problem in ISSUE_TEXT:
            limited[identity] = ISSUE_TEXT[problem]
    linked = set()
    if requests and incident is not None:
        from .industry_automation import IndustryAlarm
        from .industry_incidents import MERGE_WINDOW
        linked = set(db.scalars(select(IndustryAlarm.signal_id).filter_by(workspace_id=p.workspace_id,
            task_id=incident.id, release_id=incident.release_id).where(IndustryAlarm.signal_id.in_(requests.keys()))))
    for item in readings:
        key = item['observation_id']
        if key in unverified:
            item.update(view_unverified=True,coverage='unknown',metric_ok=False)
        if key in requests:
            if alarms_only:
                item['supplement_request'] = requests[key]
            elif incident is not None and requests[key][0]==incident.id:
                late = datetime.fromisoformat(item['observed_at']) >= incident.created_at + MERGE_WINDOW
                separate = item['verdict']=='alarm' and key not in linked
                if late or separate:
                    reason = '补拍报警，需单独核对' if separate else '补拍较晚，仅供回顾'
                    item.update(review_only=reason, verdict='unknown', metric_ok=False)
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
        elif message := limited.get(item['observation_id']):
            item.update(picture_issue=message, metric_ok=False)
            if item['verdict']!='alarm':
                item['verdict']='unknown'
            item['summary'] += '，'+message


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
    for receipt, received_at in db.execute(select(Audit, Observation.created_at)
            .join(Observation, Observation.id == Audit.object_id)
            .where(Audit.workspace_id==p.workspace_id, Observation.workspace_id==p.workspace_id,
            Audit.action==_ACTION, Audit.object_id.in_(ids))):
        value = receipt.data
        if (value['app']==row.app_id and value['release']==row.release_id and
                value['input_hash']==ids[receipt.object_id]['input_hash']):
            result[receipt.object_id] = dict(value)
            if value.get('gateway_upload') is True:
                result[receipt.object_id]['camera_received_at'] = received_at.astimezone(timezone.utc).isoformat()
    if result:
        from .industry_camera import task_point
        point = task_point(db,p,row)
        expected = digest([row.id,point['revision']]) if point else None
        for finding in db.scalars(select(Audit).filter_by(workspace_id=p.workspace_id,
                action='industry.video.frame').where(Audit.object_id.in_(result))):
            key = finding.object_id
            result[key] = {**result[key], 'assessment': finding.data.get('reason'),
                           'signal_missing': finding.data.get('signal_missing') is True}
            if (expected and finding.data.get('supplement_task')==row.id
                    and finding.data.get('supplement_key')==expected
                    and finding.data.get('supplement_grant')==ids[key]['grant_id']
                    and finding.data.get('supplement_version')==ids[key]['grant_version']
                    and ids[key].get('coverage')=='inside'
                    and not any(finding.data.get(k) for k in
                                ('signal_missing','view_changed','view_unverified','picture_issue'))):
                result[key]['supplement'] = True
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
            if not value:
                value = references(db,p,row,history(db,p,app,row,identity,poll=True)).get(identity)
        if value:
            photo, content = _photo(db, p, value['image'], value['sha'])
            return Response(content, media_type=photo.media_type, headers={
                'X-Content-Type-Options':'nosniff', 'Cache-Control':'private, no-store',
                'Content-Security-Policy':"default-src 'none'"})
    raise HTTPException(404, '该警情没有这张可用的画面。')

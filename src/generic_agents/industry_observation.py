"""Read processed, explicitly bound observations without contacting a sensor.

An observation represents a reported measurement, not a confirmed emergency.
Only a named smoke measurement can initiate smoke verification. Public imagery
has a separate grants table and is never read through this path.
"""
from datetime import datetime, timedelta, timezone
from math import isfinite
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Response
from pydantic import Field, StrictBool, model_validator
from sqlalchemy import Boolean, DateTime, ForeignKey, UniqueConstraint, func, select
from sqlalchemy.orm import Mapped, mapped_column

from .contracts import Contract, digest
from .industry_camera import CameraView, coverage, task_point
from .fire_fusion import CONTEXT, project, relate
from . import industry_himawari as ahi
from .industry_preview import load_app
from .instance_observation_catalog import ensure_current_principal
from .models import Base, Capability, DomainInstance, Entity, Membership, Observation, Payload, Row, Scoped, User, now
from .observation_integrity import CHECK_ERRORS, checked_report
from .observation_time_anchor_v135 import processing_anchor
from .services import audit, published, require, scoped
from .setup_api import DB, P
from .setup_content_review import _lock_actor
from .simulation_observation_origin_v177 import guard as simulation_guard


router = APIRouter(prefix='/api/industry-apps/{app_id}/observation-grants')
_KINDS = {'camera': '摄像头', 'sensor': '传感器', 'satellite': '遥感影像', 'field': '现场', 'other': '观测点'}
_METRICS = {'smoke_detected': '烟雾信号', 'smoke_concentration': '烟雾浓度',
            'smoke_probability': '烟雾概率', 'thermal_anomaly': '卫星热异常', 'fire_weather': '火场气象', 'anomaly': '一般异常'}
_CHANGED = '授权或来源已变更，请刷新后重新核对。'


class IndustryObservationGrant(Row, Scoped, Payload, Base):
    __tablename__ = 'industry_observation_grants'
    __table_args__ = (UniqueConstraint('workspace_id', 'app_id', 'release_id', 'entity_id',
                                       'source_id', 'extractor_id'),)
    app_id: Mapped[str] = mapped_column(ForeignKey('domain_instances.id'))
    release_id: Mapped[str] = mapped_column(ForeignKey('domain_instance_releases.id'))
    entity_id: Mapped[str] = mapped_column(ForeignKey('resource_entities.id'))
    source_id: Mapped[str] = mapped_column(ForeignKey('capabilities.id'))
    extractor_id: Mapped[str] = mapped_column(ForeignKey('capabilities.id'))
    actor_id: Mapped[str] = mapped_column(ForeignKey('users.id'))
    enabled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    bound: Mapped[bool] = mapped_column(Boolean)


class Binding(Contract):
    entity_id: UUID
    source_id: UUID
    extractor_id: UUID
    source: Literal['camera', 'sensor', 'satellite', 'field', 'other']
    camera_view: CameraView | None = None
    himawari: ahi.Himawari | None = None
    business_keys: list[str] | None = Field(default=None, max_length=256)
    release_id: UUID | None = None
    metric: Literal['thermal_anomaly', 'fire_weather', 'smoke_detected', 'smoke_concentration', 'smoke_probability', 'anomaly']
    threshold: float | None = Field(default=None, strict=True, gt=0, allow_inf_nan=False)
    max_age_seconds: int = Field(strict=True, ge=60, le=86400)
    bound: StrictBool
    version: int = Field(strict=True, ge=0, le=2147483647)

    @model_validator(mode='after')
    def valid_cutoff(self):
        if self.bound and self.himawari and (self.source != 'satellite'
                or self.metric != 'thermal_anomaly' or self.max_age_seconds < 1200):
            raise ValueError('葵花九号仅用于卫星热异常，有效期需至少 1200 秒。')
        if self.camera_view is not None and self.source != 'camera':
            raise ValueError('只有摄像头可设置机位视野。')
        if self.metric in CONTEXT and self.source != CONTEXT[self.metric]:
            raise ValueError('请核对卫星或气象监测来源。')
        numeric = self.metric in ('smoke_probability', 'smoke_concentration')
        if numeric != (self.threshold is not None):
            raise ValueError('请为浓度或概率指定阈值，开关量无需指定。')
        if self.metric == 'smoke_probability' and self.threshold > 1:
            raise ValueError('烟雾概率上限为 1。')
        return self


def _grants(p, app):
    g = IndustryObservationGrant
    return select(g).where(g.workspace_id == p.workspace_id, g.app_id == app['id'],
                           g.release_id == app['release_id'])


def _eligible(cap):
    """Restrict to the ordinary extraction pipeline, not maps, demos or previews."""
    data = cap.data
    execution = data.get('execution', {})
    adapter = execution.get('adapter')
    if 'perception' not in data.get('allowed_agent_roles', []):
        return False
    if (cap.namespace == 'public_observation' or _excluded(data.get('specification', {}))
            or _excluded(data.get('data_policy', {})) or _excluded(execution)):
        return False
    if cap.kind == 'source':
        return adapter in ('upload', 'mqtt_source', 'media_source')
    return (cap.kind in ('tool', 'specialist_model') and
            ((adapter == 'builtin' and execution.get('handler') == 'numeric_rules') or
             adapter in ('cloud_extractor', 'local_specialist')))


def _excluded(data):
    return (any(data.get(key) for key in ('simulation', 'simulation_origin', 'simulated', 'public',
                                           'public_reference', 'demo', 'replay', 'test_only', 'candidate_only'))
            or data.get('origin_kind') in ('simulated_equipment', 'public', 'demo', 'replay')
            or data.get('source_type') in ('public', 'simulated', 'demo', 'replay'))


def _entity_ok(entity):
    return (bool(entity.external_id.strip()) and entity.external_id == entity.external_id.strip()
            and (not entity.valid_until or entity.valid_until > now()) and not _excluded(entity.data))


def _pins(db, p, entity_id, source_id, extractor_id, source_kind):
    entity = scoped(db, Entity, entity_id, p)
    package = published(db, p, entity.schema_capability_id, 'domain_package')
    source = published(db, p, source_id, 'source')
    extractor = published(db, p, extractor_id)
    return _checked_pins(entity, package, source, extractor, source_kind)


def _checked_pins(entity, package, source, extractor, source_kind):
    declared = source.data['specification'].get('source_type')
    if (not _entity_ok(entity) or not _eligible(source) or not _eligible(extractor)
            or (declared in _KINDS and source_kind != declared)):
        raise HTTPException(409, '请选择可用的监测对象、观测来源和提取器。')
    basis = {'subject': entity.external_id, 'entity_type': entity.entity_type, 'entity_id': entity.id,
             'capabilities': [[cap.id, cap.version, cap.content_hash] for cap in (source, extractor, package)]}
    return entity.external_id, digest(basis)


def _valid(db, p, grant):
    if not grant.bound:
        return False
    active = db.scalar(select(User.id).join(Membership, User.id == Membership.user_id).where(
        User.id == grant.actor_id, User.active.is_(True), Membership.workspace_id == p.workspace_id,
        Membership.role == 'admin'))
    if not active:
        return False
    try:
        subject, pin = _pins(db, p, grant.entity_id, grant.source_id, grant.extractor_id, grant.data['source'])
        return subject == grant.data['subject'] and pin == grant.data['pin']
    except CHECK_ERRORS:
        return False


def _targets(app, metric):
    # A smoke measurement has a specific meaning in the forestry workflow.
    # Custom applications without a dedicated fire process can designate their own.
    businesses = app['businesses']
    fire = [b['key'] for b in businesses if (b.get('sheet') or {}).get('code') == 'smoke']
    if metric == 'anomaly':
        return [b['key'] for b in businesses if b['key'] not in fire]
    return fire or [b['key'] for b in businesses if not b.get('sheet')]


def _recipients(app, data):
    targets = _targets(app, data['metric'])
    selected = data.get('business_keys')
    if selected is not None:
        return [key for key in targets if key in selected] if isinstance(selected, list) else []
    # Keep unambiguous historical bindings functional. Never infer permission
    # for several workflows merely because they use the same parcel.
    if len(app['businesses']) == 1 or (data['metric'] != 'anomaly' and len(targets) == 1):
        return targets
    return []


def _view(grant, available):
    return dict(entity_id=grant.entity_id, source_id=grant.source_id, extractor_id=grant.extractor_id,
                bound=grant.bound, version=grant.version, available=available,
                **{k: grant.data[k] for k in ('business_keys', 'camera_view', 'himawari') if k in grant.data},
                **{k: grant.data[k] for k in ('source', 'metric', 'threshold', 'max_age_seconds', 'subject')})


def _active(app):
    if app.get('execution') != 'agents':
        raise HTTPException(409, '请先启用业务应用的智能办理。')


@router.get('')
def choices(app_id: UUID, p: P, db: DB, response: Response):
    require(p, 'admin')
    ensure_current_principal(db, p)
    response.headers['Cache-Control'] = 'no-store'
    app = load_app(db, p, str(app_id))
    _active(app)
    fire = _targets(app, 'smoke_detected')
    other = _targets(app, 'anomaly')
    supports_ahi = any((b.get('sheet') or {}).get('code') == 'smoke' for b in app['businesses'])
    result = {'sources': [], 'extractors': [], 'entities': [], 'grants': [], 'supports_camera_view': True, 'supports_fire_context': True,
              'release_id': app['release_id'],
              'businesses': [dict(key=b['key'], name=b['name'], smoke=b['key'] in fire, anomaly=b['key'] in other)
                             for b in app['businesses']]}
    if supports_ahi:
        result.update(supports_himawari=True, himawari_pair=ahi.pair(db,p))
    for cap in db.scalars(select(Capability).where(
            Capability.workspace_id == p.workspace_id, Capability.status == 'published',
            Capability.kind.in_(('source', 'specialist_model', 'tool'))).order_by(Capability.created_at)):
        try:
            if _eligible(published(db, p, cap.id)):
                key = 'sources' if cap.kind == 'source' else 'extractors'
                result[key].append({'id': cap.id, 'name': cap.data['description'][:120],
                                    **({'himawari':True} if supports_ahi and ahi.compatible(cap) else {})})
        except CHECK_ERRORS:
            continue
    for entity in db.scalars(select(Entity).where(Entity.workspace_id == p.workspace_id).order_by(Entity.external_id)):
        try:
            if _entity_ok(entity) and published(db, p, entity.schema_capability_id, 'domain_package'):
                result['entities'].append({'id': entity.id, 'name': entity.external_id})
        except CHECK_ERRORS:
            continue
    for grant in db.scalars(_grants(p, app).order_by(IndustryObservationGrant.created_at)):
        view = _view(grant, _valid(db, p, grant) and bool(_recipients(app, grant.data)))
        if 'himawari' in view:
            view['himawari_status'] = ahi.status(db, p, grant, view['available'])
        result['grants'].append(view)
    return result


def _fire_admin(app_id, p, db, *, write=True):
    require(p, 'admin')
    app = load_app(db, p, str(app_id), for_write=write)
    ensure_current_principal(db, p)
    _active(app)
    if not any((b.get('sheet') or {}).get('code') == 'smoke' for b in app['businesses']):
        raise HTTPException(409, '请先配置森林防火业务。')
    return app


@router.get('/himawari/{observation_id}/images')
def infrared_images(app_id: UUID, observation_id: UUID, p: P, db: DB, response: Response):
    response.headers['Cache-Control'] = 'private, no-store'
    app = _fire_admin(app_id, p, db, write=False)
    receipt = ahi.HimawariReceipt
    source = select(receipt.grant_id).filter_by(workspace_id=p.workspace_id,
                                                observation_id=str(observation_id))
    grant = db.scalar(_grants(p, app).where(IndustryObservationGrant.id.in_(source)))
    if grant and grant.data.get('himawari') and _valid(db, p, grant) and _recipients(app, grant.data):
        state = ahi.status(db, p, grant, True, image_id=str(observation_id))
        if state.get('frames'):
            return state['frames']
    raise HTTPException(404, '此时次影像已不可用，请刷新监测来源。', headers={'Cache-Control': 'no-store'})


@router.get('/himawari/reviews')
def heat_reviews(app_id: UUID, p: P, db: DB, response: Response, include_recent: bool = False,
                 include_interrupted: bool = False):
    from .industry_himawari_reviews import reviews
    response.headers['Cache-Control'] = 'no-store'
    return reviews(db, p, _fire_admin(app_id, p, db, write=False), include_recent=include_recent,
                   include_interrupted=include_interrupted)


@router.post('/himawari/reviews/{episode}')
def review_heat(app_id: UUID, episode: UUID, body: ahi.HeatReview, p: P, db: DB):
    from .industry_himawari_reviews import reviews
    app = _fire_admin(app_id, p, db)
    _lock_actor(db, p)
    ensure_current_principal(db, p)
    result = reviews(db, p, app, str(episode), body)
    db.commit()
    return result


@router.post('/monitoring-objects', status_code=201)
def register_site(app_id: UUID, body: ahi.ObjectName, p: P, db: DB):
    _fire_admin(app_id, p, db)
    result = ahi.create_site(db, p, body)
    db.commit()
    return result


@router.post('/himawari')
def register_satellite(app_id: UUID, p: P, db: DB):
    _fire_admin(app_id, p, db)
    result = ahi.pair(db, p, create=True)
    db.commit()
    return result


@router.put('')
def authorize(app_id: UUID, body: Binding, p: P, db: DB):
    require(p, 'admin')
    scoped(db, DomainInstance, str(app_id), p, True)
    app = load_app(db, p, str(app_id), for_write=body.bound)
    _active(app)
    _lock_actor(db, p)
    ensure_current_principal(db, p)
    key = {k: str(getattr(body, k)) for k in ('source_id', 'extractor_id', 'entity_id')}
    grant = db.scalar(_grants(p, app).filter_by(**key).with_for_update())
    if (grant.version if grant else 0) != body.version or (not body.bound and not (grant and grant.bound)):
        raise HTTPException(409, _CHANGED)
    if body.release_id and str(body.release_id) != app['release_id']:
        raise HTTPException(409, _CHANGED)
    if body.bound:
        targets = _targets(app, body.metric)
        selected = body.business_keys
        if selected is not None:
            if not body.release_id:
                raise HTTPException(409, _CHANGED)
            if not selected or len(set(selected)) != len(selected) or not set(selected) <= set(targets):
                raise HTTPException(422, '请选择与监测指标相符的业务。')
        elif (body.release_id or len(app['businesses']) > 1) and not _recipients(app, {'metric': body.metric}):
            raise HTTPException(422, '请先指定使用这项观测的业务。')
        subject, pin = _pins(db, p, **key, source_kind=body.source)
        if not body.himawari and ahi.dedicated(published(db, p, key['source_id'], 'source')):
            raise HTTPException(422, '请设置葵花九号自动接收的经纬度。')
        if body.himawari and (not any((b.get('sheet') or {}).get('code') == 'smoke'
                                      for b in app['businesses'])
                              or not ahi.suitable(db, p, key['source_id'], key['extractor_id'])):
            raise HTTPException(422, '请选择葵花九号来源和卫星热异常判读规则。')
        for other in db.scalars(_grants(p, app).filter_by(bound=True)):
            if other.entity_id != key['entity_id'] and other.data['subject'] == subject:
                raise HTTPException(409, '对象编号重复，请先停用同名对象的授权。')
        if not grant:
            grant = IndustryObservationGrant(workspace_id=p.workspace_id, app_id=app['id'],
                                             release_id=app['release_id'], **key)
            db.add(grant)
        previous = grant.data or {}
        policy = dict(subject=subject, pin=pin, source=body.source, metric=body.metric,
                      threshold=body.threshold, max_age_seconds=body.max_age_seconds)
        if selected is not None:
            policy['business_keys'] = selected
        if body.himawari:
            policy['himawari'] = body.himawari.model_dump(exclude_unset=True)
        elif previous.get('himawari') and 'himawari' not in body.model_fields_set:
            raise HTTPException(409, '请刷新后核对卫星自动接收设置。')
        if body.source == 'camera':
            if body.camera_view:
                policy['camera_view'] = body.camera_view.model_dump()
            elif 'camera_view' not in body.model_fields_set and 'camera_view' in previous:
                policy['camera_view'] = previous['camera_view']
        grant.enabled_at = now()
        # Re-enabling the same rule may restore a case's original alert. Changing
        # the meaning of a reading must never reinterpret that receipt.
        keys = ('subject', 'pin', 'source', 'metric', 'threshold', 'camera_view', 'himawari')
        if previous and any(previous.get(k) != policy.get(k) for k in keys):
            policy['rule_since'] = grant.enabled_at.isoformat()
        elif 'rule_since' in previous:
            policy['rule_since'] = previous['rule_since']
        grant.data = policy
    elif 'himawari' in body.model_fields_set and body.himawari is None and grant.data.get('himawari'):
        grant.data = {k:v for k,v in grant.data.items() if k != 'himawari'}
    grant.actor_id = p.user_id
    grant.version = body.version + 1
    grant.bound = body.bound
    if body.version:
        # The grant lock also fences the video worker. Do not retain
        # landmarks beyond the authority that supplied the original view.
        from . import fire_area_guard, industry_video
        watch = industry_video._row(db, p, grant, lock=True)
        if watch:
            fire_area_guard.discard(db, watch)
    db.flush()
    ahi.configure(db, grant)
    result = _view(grant, body.bound and bool(_recipients(app, grant.data)))
    audit(db, p, 'industry.observation.grant', grant.id,
          {'app_id': app['id'], 'release_id': app['release_id'], 'binding': {k: v for k, v in result.items() if k not in ('camera_view','himawari')},
           'satellite_authorization': digest(result['himawari']) if 'himawari' in result else None,
           'view_configured': 'camera_view' in result})
    db.commit()
    return result


def _evaluate(data, attributes):
    """Do not infer a smoke event from arbitrary anomaly tags or untyped text."""
    metric = data['metric']
    value = attributes.get(metric)
    if metric in ('anomaly', 'smoke_detected'):
        if type(value) is not bool:
            return 'unknown', '未取得有效' + _METRICS[metric]
        if metric == 'anomaly':
            return ('alarm', '发现一般异常') if value else ('clear', '未发现一般异常')
        return ('alarm', '疑似烟雾') if value else ('clear', '未检测到烟雾')
    threshold = data['threshold']
    if (type(value) not in (float, int) or value < 0 or not isfinite(value)
            or (metric == 'smoke_probability' and value > 1)):
        return 'unknown', '未取得有效' + _METRICS[metric]
    return ('alarm' if value >= threshold else 'clear',
            f'{_METRICS[metric]} {value:g}，阈值 {threshold:g}')


def _reading(db, p, grant, obs, *, checking=False, predecessor=False, with_pixel=False):
    proof = ahi.proof(db, grant, obs)
    if proof is None:
        return None
    original = obs.data.get('original_request')
    if (not original or original.get('startup_mode') not in ('automatic', 'manual')
            or not original.get('observed_at') or obs.data.get('original_acquisition_reception_only')
            or _excluded(obs.data) or _excluded(obs.data.get('attributes', {}))
            or simulation_guard(db, p, obs) is not None):
        return None
    report = checked_report(db, p, obs)
    if obs.data.get('mqtt_receipt_id'):
        from .mqtt_observations import guard
        guard(db, p, obs, execution=True, result=report['extracted'])
    if (report['review'] == 'rejected' or _excluded(report['attributes'])
            or (obs.data.get('human_verification') and not report['review'])):
        return None
    processing_anchor(db, p, obs)
    context = {}
    metric = grant.data['metric']
    if metric in CONTEXT:
        facts = project(metric,report['attributes'],obs.observed_at)
        if metric == 'thermal_anomaly':
            # Local receipt, never a time asserted by the image provider.
            context['thermal_received_at'] = obs.created_at.astimezone(timezone.utc).isoformat()
        if with_pixel and facts and 'lat' in facts:
            # A signed grid cell is more specific than its reported footprint.
            # Uploaded observations have only their grant and declared geometry.
            grid = (digest([proof['satellite'], proof['segment'], proof['pixel']])
                    if proof else digest(report['attributes'].get('satellite')))
            context['_pixel'] = (grid, facts['lat'], facts['lon'], facts['radius'])
            if proof and proof['satellite'] == 'Himawari-9':
                context['_native_pixel'] = proof['pixel']
        if proof:
            context['satellite_received_at'] = obs.created_at.astimezone(timezone.utc).isoformat()
            if facts and facts.get('persistent') and not predecessor:
                if ahi.prior_run(db, p, grant, proof['slot'], proof['pixel'], obs.observed_at,
                                 stamp13=proof.get('observed13_at')) != 2:
                    facts.update(persistent=False, text='热异常待复测')
        if not facts and not checking:
            return None
        context['context'] = facts
        verdict, result = 'unknown', facts['text'] if facts else '观测信息不完整'
        metric_ok = bool(facts)
    else:
        verdict, result = _evaluate(grant.data, report['attributes'])
        metric_ok = verdict != 'unknown'
    source = grant.data['source']
    if source == 'camera' and grant.data['metric'] == 'smoke_probability' and verdict == 'clear':
        # A detector below its alert threshold is not evidence of absence.
        verdict, result = 'unknown', result + '，未达告警线'
    return dict(**context, **({'metric_ok': metric_ok} if checking else {}),
                source=source, verdict=verdict, summary=f'{_KINDS[source]}：{result}',
                metric=grant.data['metric'], entity_id=obs.entity_id, subject=grant.data['subject'],
                signal_id=obs.id, observation_id=obs.id,
                observed_at=obs.observed_at.astimezone(timezone.utc).isoformat(),
                startup_mode=original['startup_mode'], input_hash=obs.data['input_hash'],
                binding=digest(grant.data),
                source_id=obs.source_id, invocation_id=report['invocation_id'],
                grant_id=grant.id, grant_version=grant.version)


def _thermal_history(items):
    """Keep all valid heat leads and only the last follow-up per affected cell.

    Input is newest first, within one grant, one case and its freshness window.
    Earlier leads still require review even when the next pass is clear.
    """
    latest = {}
    for item in items:
        pixel = item.get('_pixel')
        if pixel is None:
            continue
        recent = latest.setdefault(pixel, item)
        # During intake even a quiet or obscured pixel can be a recheck.
        # The exact pixel key includes the instrument and reported geometry.
        if item.get('context_alert'):
            if recent['observed_at'] == item['observed_at']:
                latest[pixel] = item  # simultaneous reports never supersede a lead
            else:
                item['thermal_rechecked'] = True
                if not recent.get('context_alert'):
                    recent['rechecks_lead'] = True
    for item in items:
        item.pop('_pixel', None)
        if item.pop('rechecks_lead', False):
            item['thermal_update'] = True
        elif item.get('thermal_update'):
            continue  # outside intake, show only a recheck of a valid earlier lead
        yield item


def _incident_filter(db, row, point):
    """Never borrow an alert from a different case, including a previous version."""
    from .industry_automation import IndustryAlarm
    from .industry_incidents import MERGE_WINDOW
    from .industry_task_models import IndustryTask
    from .models import Audit
    from .fire_notice import live_case
    from .fire_area_dispatch import independent_source, origin
    separate = origin(db,row) is not None
    same = (live_case(IndustryTask), independent_source(), IndustryTask.workspace_id == row.workspace_id, IndustryTask.app_id == row.app_id,
            IndustryTask.subject == row.subject, IndustryTask.business_key == row.business_key)
    previous = db.scalar(select(func.max(func.least(
        IndustryTask.completed_at, IndustryTask.created_at + MERGE_WINDOW))).where(
        *same, IndustryTask.created_at < row.created_at))
    start = row.created_at - MERGE_WINDOW
    if previous:
        start = max(start, min(previous, row.created_at))
    linked = select(IndustryAlarm.task_id).join(
        IndustryTask, IndustryTask.id == IndustryAlarm.task_id).where(
        IndustryAlarm.workspace_id == row.workspace_id, IndustryTask.workspace_id == row.workspace_id,
        IndustryTask.app_id == row.app_id, IndustryAlarm.signal_id == Observation.id)
    # Supplementary readings may precede the report. Stop at the next
    # independent case or the end of the correlation window, whichever is first.
    following = db.scalar(select(func.min(IndustryTask.created_at)).where(
        *same, IndustryTask.created_at > row.created_at))
    end = row.created_at + MERGE_WINDOW
    if following:
        end = min(end, following)
    # A requested photo belongs to a specific confirmed location, even if a
    # later case at the same site opened while a camera was unavailable.
    assigned = select(Audit.id).where(Audit.workspace_id==row.workspace_id,
        Audit.action=='industry.video.frame', Audit.object_id==Observation.id,
        Audit.data['supplement_task'].as_string().is_not(None))
    visible = linked.where(IndustryAlarm.task_id == row.id).exists()
    if not separate:
        visible |= (~linked.exists() & ~assigned.exists() &
                    (Observation.observed_at >= start) & (Observation.observed_at < end))
    if point:
        # A later independent alarm keeps its own intake. The camera's
        # requester may still inspect the photo, with no extra vote.
        visible |= assigned.where(Audit.data['supplement_task'].as_string()==row.id,
            Audit.data['signal_missing'].as_boolean().is_not(True),
            Audit.data['view_changed'].as_boolean().is_not(True),
            Audit.data['view_unverified'].as_boolean().is_not(True),
            Audit.data['picture_issue'].as_string().is_(None),
            Audit.data['supplement_key'].as_string()==digest([row.id,point['revision']])).exists()
    # A previous case can still be under review after its intake window.
    # Its thermal leads must not become opening votes in the next case.
    # Even after that case closes, keep overlap readings unassigned.
    earlier = select(IndustryTask.id).where(
        *same, IndustryTask.id != row.id, IndustryTask.created_at <= row.created_at,
        (IndustryTask.status != 'completed') | (IndustryTask.completed_at >= Observation.observed_at))
    # A 10-minute cadence can first establish persistence after intake.
    # Retain that lead in the original case only up to the next intake.
    later = None
    if point and row.status != 'completed':
        later = (live_case(row) & ~assigned.exists() & ~linked.exists()
                 & (Observation.observed_at >= row.created_at + MERGE_WINDOW))
        if following:
            later &= Observation.observed_at < following
    return visible, later, ~earlier.exists(), following


def _read(db, p, app, *, subject=None, business_key=None, since=None, alarms_only=False,
          incident=None, recorded=None, checking=False, legacy_footprint=False):
    if app.get('execution') != 'agents':
        return []
    current = load_app(db, p, app['id'])
    if current.get('execution') != 'agents' or current['release_id'] != (app.get('active_release_id') or app['release_id']):
        return []
    if app['release_id'] != current['release_id']:
        # Only the live version may raise new alerts. A historic task must
        # belong to the same verified lineage before it can consult a feed.
        if alarms_only:
            return []
        try:
            app = load_app(db, p, app['id'], release_id=app['release_id'])
        except HTTPException:
            return []
    from .industry_automation import IndustryAlarm, settings_for
    from .industry_incidents import MERGE_WINDOW
    from .industry_task_models import IndustryTask
    if not settings_for(db, current, p.workspace_id).enabled:
        return []
    if isinstance(since, str):
        since = datetime.fromisoformat(since)
    if since is not None and (not isinstance(since, datetime) or since.tzinfo is None):
        raise ValueError('请提供含时区的观测起始时间。')
    smoke = alarms_only or any(b['key'] == business_key and b.get('sheet', {}).get('code') == 'smoke'
                               for b in app['businesses'])
    until = now()
    grants = _grants(p, current).filter_by(bound=True)
    if subject is not None:
        grants = grants.where(IndustryObservationGrant.data['subject'].as_string() == subject)
    point = task_point(db, p, incident) if incident is not None else None
    case_filter, later, thermal_available, following = (_incident_filter(db, incident, point)
        if incident is not None and recorded is None else (None, None, None, None))
    answers = []
    for grant in db.scalars(grants.execution_options(populate_existing=True)):
        if grant.data['metric'] in CONTEXT and (alarms_only or (incident is None and not checking)):
            continue
        if smoke and grant.data['metric'] == 'anomaly':
            continue
        if not checking:
            permitted = _recipients(current, grant.data)
            if not permitted or (not alarms_only and business_key not in permitted):
                continue
            if app['release_id'] != current['release_id']:
                # A key may be reused in a new version. Retain only the
                # dedicated smoke lineage used to settle an active incident.
                if not smoke or business_key not in _targets(app, grant.data['metric']):
                    continue
        if not _valid(db, p, grant):
            continue
        start = until - timedelta(seconds=grant.data['max_age_seconds'])
        if since is not None:
            start = max(since, start)
        records = select(Observation).where(
            Observation.workspace_id == p.workspace_id, Observation.entity_id == grant.entity_id,
            Observation.source_id == grant.source_id, Observation.status == 'processed',
            Observation.data['extractor_id'].as_string() == grant.extractor_id,
            Observation.observed_at <= until).order_by(Observation.observed_at.desc(), Observation.id.desc())
        if not alarms_only and grant.data['source'] == 'camera':
            # A clock correction or longer age limit must not turn an expired
            # notification back into a current reading.
            from .fire_notice import was_delayed
            records = records.where(~was_delayed(p.workspace_id,Observation.id))
        if incident is not None:
            # A re-enabled grant can resume its original alert, never import
            # unrelated data from the interval without authorization. The
            # live source, object, extractor, age and receipt checks still apply.
            own_alert = select(IndustryAlarm.id).where(
                IndustryAlarm.workspace_id == p.workspace_id,
                IndustryAlarm.release_id == incident.release_id,
                IndustryAlarm.task_id == incident.id,
                IndustryAlarm.signal_id == Observation.id).exists()
            if grant.data.get('rule_since'):
                records = records.where(Observation.created_at >= datetime.fromisoformat(grant.data['rule_since']))
            records = records.where((Observation.created_at >= grant.enabled_at) | own_alert)
        if checking or incident is None:
            # Changing workflows or the metric cannot reclassify previous
            # receipts. Only a fire case can retain its own original alarm.
            records = records.where(Observation.created_at >= grant.enabled_at)
        if recorded is not None:
            # Archived decisions use the exact records signed at decision time.
            # Current permissions and all receipt checks still apply.
            records = records.where(Observation.id.in_(recorded))
        elif alarms_only and grant.data['source']=='camera' and grant.data['metric']=='smoke_probability':
            from .fire_notice import tagged
            # Delivery can be delayed by the job queue. This exception is confined
            # to notification discovery and never relaxes the evidence time window.
            records = records.where((Observation.observed_at >= start) | tagged(p.workspace_id,grant))
        else:
            records = records.where(Observation.observed_at >= start)
        thermal = (incident is not None and smoke and grant.data['metric'] == 'thermal_anomaly'
                   and grant.data['source'] == 'satellite')
        if case_filter is not None:
            if thermal:
                records = records.where(thermal_available)
            if thermal and later is not None and app['release_id'] == current['release_id']:
                records = records.where(case_filter | later)
            else:
                records = records.where(case_filter)
        if alarms_only:
            # An authorization never retroactively creates notifications.
            # Cheap database filters only prune work; receipt validation and
            # strict metric typing are still required before any notification.
            claimed = select(IndustryAlarm.id).where(
                IndustryAlarm.workspace_id == p.workspace_id,
                IndustryAlarm.task_id.in_(select(IndustryTask.id).where(
                    IndustryTask.workspace_id == p.workspace_id, IndustryTask.app_id == app['id'])),
                IndustryAlarm.signal_id == Observation.id).exists()
            metric = grant.data['metric']
            reading = Observation.data['extracted']['attributes'][metric]
            records = records.where(Observation.created_at >= grant.enabled_at, ~claimed)
            if metric == 'smoke_detected':
                records = records.where(reading.astext == 'true')
            else:
                records = records.where(func.jsonb_typeof(reading) == 'number',
                                        reading >= func.to_jsonb(grant.data['threshold']))
        sight = None
        thermal_items = []
        if incident is not None and grant.data['source'] == 'camera':
            sight = coverage(grant.data.get('camera_view'), point)
        for obs in db.scalars(records.execution_options(populate_existing=True)):
            try:
                item = _reading(db, p, grant, obs, checking=checking or sight is not None, with_pixel=thermal)
                if alarms_only and obs.observed_at < start:
                    from .fire_notice import authenticated
                    if not item or not authenticated(db,p,app,grant,obs,item):
                        continue
                    item['delayed']=True
            except CHECK_ERRORS + (OverflowError, AttributeError):
                continue
            if item and (not alarms_only or item['verdict'] == 'alarm'):
                if incident is not None and item.get('context'):
                    followup = thermal and obs.observed_at >= incident.created_at + MERGE_WINDOW
                    native = item.pop('_native_pixel', None)
                    # Preserve the wording signed in old closed decisions, never
                    # the radius-only policy for new or ongoing investigations.
                    relate(item, point, incident, followup=followup,
                           native_pixel=None if legacy_footprint and recorded is not None else native)
                    if followup and not (item.get('context_alert') or item.get('thermal_update')):
                        continue
                    if thermal:
                        thermal_items.append(item)
                        continue
                if sight:
                    item['coverage'], item['basis'] = sight
                    # A negative frame outside the verified field cannot clear
                    # the incident. Keep every alarm, including the original.
                    if sight[0] != 'inside' and item['verdict'] == 'clear':
                        item.update(verdict='unknown', summary='摄像头：视野未经确认，无法排除异常')
                answers.append(item)
                if not alarms_only and incident is None:
                    # Per source and object, use the latest valid receipt only.
                    break
        for item in _thermal_history(thermal_items):
            if (recorded is None and item.get('context_alert') and not item.get('thermal_rechecked')
                    and grant.data.get('himawari') and incident.status != 'completed'
                    and app['release_id'] == current['release_id']):
                gap = ahi.interruption(db, grant, item['observation_id'])
                if gap and (not following or datetime.fromisoformat(gap['interrupted_at']) < following):
                    item.update(thermal_rechecked=True, scan_gap=gap)
            answers.append(item)
    from .industry_camera_reports import mark_missing
    mark_missing(db, p, answers, alarms_only=alarms_only, incident=incident)
    if checking:
        # A loss card is neither a working monitor nor a malformed metric.
        answers = [item for item in answers if not item.get('signal_missing')]
    return sorted(answers, key=lambda item: (item['observed_at'], item['signal_id']), reverse=True)


def latest_readings(views):
    """The observation inbox and live coverage checks take one result per feed."""
    latest = {}
    for reading in views:
        latest.setdefault(reading['grant_id'], reading)
    return list(latest.values())


def read_observations(db, p, app, row, *, since=None):
    from .industry_incidents import is_smoke
    from .industry_task_models import IndustryTask
    if ((row.workspace_id, row.app_id, row.release_id) != (p.workspace_id, app['id'], app['release_id'])
            or not row.subject):
        return []
    if isinstance(row, IndustryTask) and is_smoke(app, row.business_key):
        return latest_readings(_read(db, p, app, subject=row.subject, business_key=row.business_key,
                                     since=since, incident=row))
    return _read(db, p, app, subject=row.subject, business_key=row.business_key, since=since)


def incident_readings(db, p, app, row, *, recorded=None, legacy_footprint=False):
    if ((row.workspace_id, row.app_id, row.release_id) != (p.workspace_id, app['id'], app['release_id'])
            or not row.subject or recorded == []):
        return []
    return _read(db, p, app, subject=row.subject, business_key=row.business_key, incident=row,
                 recorded=recorded, legacy_footprint=legacy_footprint)


def list_smoke_signals(db, p, app):
    """Return unclaimed smoke notifications only; task evidence remains readable."""
    return _read(db, p, app, alarms_only=True)

"""Opt-in JMA Himawari-9 context, bound to a specific released fire workflow."""
from datetime import datetime, timedelta, timezone
from typing import Literal
from fastapi import HTTPException
from pydantic import Field, model_validator
from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, UniqueConstraint, select
from sqlalchemy.orm import Mapped, mapped_column

from .contracts import Contract, EntityCreate, Manifest, digest
from .models import Audit, Base, Capability, Entity, Job, Observation, Payload, Row, Scoped, Workspace, now
from .services import create_entity, published, publish, register, scoped, validate_capability


class HimawariWatch(Row, Scoped, Payload, Base):
    __tablename__ = 'industry_himawari_watches'
    grant_id: Mapped[str] = mapped_column(ForeignKey('industry_observation_grants.id'), unique=True)
    due: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    enabled: Mapped[bool] = mapped_column(Boolean)


class HimawariReceipt(Row, Scoped, Payload, Base):
    __tablename__ = 'industry_himawari_receipts'
    __table_args__ = (UniqueConstraint('grant_id', 'grant_version', 'slot'),)
    grant_id: Mapped[str] = mapped_column(ForeignKey('industry_observation_grants.id'))
    grant_version: Mapped[int] = mapped_column(Integer)
    observation_id: Mapped[str] = mapped_column(ForeignKey('observations.id'), unique=True)
    slot: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Point(Contract):
    latitude: float = Field(strict=True, ge=-90, le=90)
    longitude: float = Field(strict=True, ge=-180, le=180)


class KnownHeat(Point):
    radius_m: float = Field(strict=True, ge=100, le=10000)


class Himawari(Point):
    fixed_sources: list[KnownHeat] = Field(default_factory=list, max_length=20)

    @model_validator(mode='after')
    def valid(self):
        from .fire_hsd import segment_number
        segment_number(self.latitude, self.longitude)
        if len({(pt.latitude, pt.longitude) for pt in self.fixed_sources}) != len(self.fixed_sources):
            raise ValueError('请移除重复的固定热源。')
        return self


NAMESPACE = 'forestry_himawari'
_PREFIX = 'ahi9:live:v1:'
_DESIGN = dict(namespace=NAMESPACE, owner='森林防火', version='1.0.0',
               allowed_agent_roles=['perception'])
_PAIR = {
    'source_id': Manifest(**_DESIGN, kind='source', name='ahi9',
        description='葵花九号双波段观测（JMA / NOAA）', execution=dict(adapter='upload'),
        specification=dict(source_type='satellite', timezone='Asia/Shanghai')),
    'extractor_id': Manifest(**_DESIGN, kind='specialist_model', name='ahi9_thermal',
        description='卫星热异常连续判读', execution=dict(adapter='builtin', handler='numeric_rules'),
        specification=dict(rules=[dict(id='persistent', field='consecutive', operator='gt', threshold=2)]))
}


def compatible(cap):
    e, s = cap.data['execution'], cap.data['specification']
    if cap.kind == 'source':
        return (e.get('adapter') == 'upload' and s.get('source_type') == 'satellite'
                and not s.get('mqtt_binding_id') and set(s) <= {'source_type', 'timezone'})
    rules = s.get('rules') or []
    return (e.get('adapter') == 'builtin' and e.get('handler') == 'numeric_rules'
            and bool(rules) and all(r.get('field') == 'consecutive' for r in rules))


def dedicated(cap):
    return cap.namespace == NAMESPACE and cap.name == 'ahi9'


def _install(db, p, definitions, *, create, reason):
    if create:
        # Serialize registration even when two apps use the same workspace.
        db.scalar(select(Workspace).where(Workspace.id == p.workspace_id).with_for_update())
    ids = {}
    for key, definition in definitions.items():
        cap = db.scalar(select(Capability).filter_by(workspace_id=p.workspace_id, namespace=NAMESPACE,
                        name=definition.name, release_version=definition.version))
        if not cap and create:
            cap = register(db, p, definition)
            validate_capability(db, p, cap.id, cap.version)
            publish(db, p, cap.id, cap.version, reason)
        if (not cap or cap.status != 'published' or cap.content_hash != digest(definition.model_dump(mode='json'))
                or cap.data != definition.model_dump(mode='json')):
            if create:
                raise HTTPException(409, '监测能力已变更，请先核对登记信息。')
            return None
        ids[key] = published(db, p, cap.id).id
    return ids


def pair(db, p, *, create=False):
    return _install(db, p, _PAIR, create=create, reason='接入葵花九号卫星热异常监测')


class ObjectName(Contract):
    name: str = Field(min_length=1, max_length=100, strict=True)


def create_site(db, p, body):
    """An ordinary workspace entity shared between authorized sensors for one subject."""
    name = body.name.strip()
    if not name or not name.isprintable():
        raise HTTPException(422, '请填写监测对象名称。')
    package = Manifest(kind='domain_package', namespace='forestry_monitoring', name='sites',
        owner='森林防火', version='1.0.0', description='林区监测对象',
        specification={'entity_schemas':{'site':{'type':'object','required':['name'],
            'properties':{'name':{'type':'string','minLength':1,'maxLength':100}},
            'additionalProperties':False}}})
    ids = _install(db, p, {'package':package}, create=True, reason='登记林区监测对象')
    if db.scalar(select(Entity.id).filter_by(workspace_id=p.workspace_id, external_id=name).limit(1)):
        raise HTTPException(409, '已有同名监测对象，请从列表选择或更换名称。')
    row = create_entity(db, p, EntityCreate(package_id=ids['package'], entity_type='site',
                        external_id=name, attributes={'name':name}))
    return dict(id=row.id, name=row.external_id)


def suitable(db, p, source_id, extractor_id):
    return (compatible(published(db, p, source_id, 'source'))
            and compatible(published(db, p, extractor_id)))


def configure(db, grant):
    watch = db.scalar(select(HimawariWatch).filter_by(workspace_id=grant.workspace_id,
                      grant_id=grant.id).with_for_update())
    enabled = bool(grant.bound and grant.data.get('himawari'))
    if not watch:
        if not enabled:
            return
        watch = HimawariWatch(workspace_id=grant.workspace_id, grant_id=grant.id)
        db.add(watch)
    watch.enabled = enabled
    watch.due = now()
    if enabled and grant.version > 1:
        # First opt-in reads the latest public image. Re-authorization cannot
        # import any scan from a previous grant or the interval without consent.
        from .industry_himawari_worker import _latest, _AVAILABILITY, _PERIOD
        watch.due = _latest(grant.enabled_at + _AVAILABILITY) + _PERIOD + _AVAILABILITY
    watch.data = dict(revision=grant.version, binding=digest(grant.data),
                      state='waiting' if enabled else 'stopped')


def proof(db, grant, obs):
    auto = grant.data.get('himawari')
    if not obs.source_record_id.startswith(_PREFIX):
        return None if auto else {}
    if not auto:
        return None
    receipt = db.scalar(select(HimawariReceipt).filter_by(workspace_id=grant.workspace_id,
                        observation_id=obs.id, grant_id=grant.id, grant_version=grant.version))
    if (not receipt or (grant.version > 1 and receipt.slot < grant.enabled_at)
            or receipt.data['binding'] != digest(grant.data)
            or obs.entity_id != grant.entity_id or obs.source_id != grant.source_id
            or obs.data.get('extractor_id') != grant.extractor_id
            or receipt.data['input_hash'] != obs.data.get('input_hash')
            or receipt.data['observed_at'] != obs.observed_at.astimezone(timezone.utc).isoformat()
            or obs.source_record_id != record_id(grant, receipt.slot)):
        return None
    expected = dict(slot=receipt.slot.astimezone(timezone.utc).isoformat(), grant=grant.id,
                    revision=grant.version, proof=digest(receipt.data))
    audit = db.scalar(select(Audit.data).filter_by(workspace_id=grant.workspace_id, object_id=obs.id,
                      action='industry.himawari.received'))
    return dict(receipt.data, slot=receipt.slot) if audit == expected else None


def interruption(db, grant, observation_id, *, watch=None):
    """A missed scan is a limitation on an earlier verified reading, never a new observation."""
    if not grant.bound or not grant.data.get('himawari'):
        return
    if watch is None:
        watch = db.scalar(select(HimawariWatch).filter_by(workspace_id=grant.workspace_id,
                          grant_id=grant.id).execution_options(populate_existing=True))
    if (not watch or not watch.enabled or watch.workspace_id != grant.workspace_id
            or watch.grant_id != grant.id or watch.data.get('revision') != grant.version
            or watch.data.get('binding') != digest(grant.data)):
        return
    # Keep the last known gap through retry and pending extraction. An older
    # deployment recorded the interruption only in the current watch state.
    gap = watch.data.get('last_interruption', watch.data)
    if not isinstance(gap, dict) or gap.get('state') not in ('solar', 'interrupted'):
        return
    try:
        at = datetime.fromisoformat(gap['slot'])
        if at > now() or at > datetime.fromisoformat(watch.data['slot']):
            return
    except (TypeError, KeyError, ValueError, OverflowError):
        return
    previous = db.scalar(select(HimawariReceipt.slot).filter_by(workspace_id=grant.workspace_id,
                         grant_id=grant.id, grant_version=grant.version, observation_id=observation_id))
    if previous and previous < at:
        return dict(interrupted_at=at.astimezone(timezone.utc).isoformat(),
                    reason='太阳干扰' if gap['state']=='solar' else '卫星观测中断')


class HeatReview(Contract):
    version: int = Field(strict=True, ge=0)
    decision: Literal['verify', 'known', 'uncertain']


def prior_run(db, p, grant, slot, pixel, stamp, *, stamp13, support=None, lock=False):
    """At most two independently verified predecessors, never a cached vote."""
    from .industry_observation import _reading
    from .fire_thermal import consecutive_pair
    from .observation_integrity import CHECK_ERRORS
    interval = timedelta(minutes=10)
    query = select(HimawariReceipt, Observation).join(
        Observation, Observation.id == HimawariReceipt.observation_id).where(
        HimawariReceipt.workspace_id == p.workspace_id, HimawariReceipt.grant_id == grant.id,
        HimawariReceipt.grant_version == grant.version,
        HimawariReceipt.slot.in_([slot-interval, slot-2*interval]),
        Observation.status == 'processed', Observation.workspace_id == p.workspace_id
    ).order_by(HimawariReceipt.slot.desc())
    if lock:
        query = query.with_for_update()
    count = 0
    for receipt, previous in db.execute(query):
        previous13 = receipt.data.get('observed13_at')
        if (receipt.slot != slot-interval or receipt.data.get('pixel') != pixel
                or not consecutive_pair(previous.observed_at, previous13, stamp, stamp13)):
            break
        try:
            reading = _reading(db, p, grant, previous, predecessor=True)
        except CHECK_ERRORS:
            break
        if not reading or reading.get('context', {}).get('anomaly') is not True:
            break
        count += 1
        if support is not None:
            support.append((receipt, previous))
        slot, stamp, stamp13 = receipt.slot, previous.observed_at, previous13
    return count


def record_id(grant, slot):
    return _PREFIX + digest([grant.id, grant.version, slot.astimezone(timezone.utc).isoformat(),
                             digest(grant.data)])


def status(db, p, grant, available, *, image_id=None):
    from .industry_observation import _reading
    from .observation_integrity import CHECK_ERRORS
    if not grant.bound:
        return dict(state='stopped')
    row = db.scalar(select(HimawariWatch).filter_by(workspace_id=p.workspace_id, grant_id=grant.id))
    if not (available and row and row.enabled and row.data['revision'] == grant.version
            and row.data['binding'] == digest(grant.data)):
        return dict(state='blocked')
    value = dict(state=row.data['state'], next_attempt=row.due.isoformat())
    if value['state'] in ('solar','interrupted'):
        value['unavailable_slot'] = row.data['slot']
    if value['state']=='waiting' and row.data.get('waiting_slot'):
        value['unavailable_slot'] = row.data['waiting_slot']
    if row.data.get('lease') and row.due <= now():
        value['state'] = 'retry'
    if not row.data.get('last'):
        return value
    obs = scoped(db, Observation, row.data['last'], p)
    value.update(observed_at=obs.observed_at.astimezone(timezone.utc).isoformat(),
                 received_at=obs.created_at.astimezone(timezone.utc).isoformat())
    if value['state'] != 'pending':
        return value
    if (now() - obs.observed_at).total_seconds() > grant.data['max_age_seconds']:
        return dict(value, state='delayed')
    if obs.status == 'processed':
        try:
            reading = _reading(db, p, grant, obs)
            if reading:
                from .fire_infrared import attach
                value.update(state='processed', summary=reading['summary'])
                attach(db, p, grant, obs, row.data.get('images'), value, image_id)
                return value
        except CHECK_ERRORS:
            pass
        return dict(value, state='invalid')
    job = db.scalar(select(Job.status).filter_by(workspace_id=p.workspace_id,
                    idempotency_key='extract:'+obs.id))
    if job not in ('queued','processing','running','retry') or obs.status in ('failed', 'rejected', 'cancelled'):
        return dict(value, state='invalid')
    return value

"""Explicit, read-only public imagery for a manual app, independent of tasks."""
from datetime import date, datetime, timedelta
from math import asinh, pi, radians, tan
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import Field, StrictBool
from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Integer, String, UniqueConstraint, select
from sqlalchemy.orm import Mapped, mapped_column

from .contracts import Contract
from .industry_preview import load_app
from .instance_observation_catalog import ensure_current_principal
from .map_access import require_config
from .models import Base, Capability, DomainInstance, Row, Scoped, now
from .public_observations import NAMESPACE, SOURCES, remote_image, verified_cap
from .services import audit, require, scoped
from .setup_api import DB, P
from .setup_content_review import _lock_actor

router = APIRouter(prefix='/api/industry-apps/{app_id}/references')
_PROVIDERS = ('nps_redwood', 'nasa_modis')
_MISSING = '此应用没有可用的公开画面授权。'
_CHANGED = '来源或授权已变更，请刷新后重试。'


class IndustrySourceGrant(Row, Scoped, Base):
    __tablename__ = 'industry_source_grants'
    __table_args__ = (
        UniqueConstraint('workspace_id', 'app_id', 'source_id'),
        CheckConstraint('version >= 1 AND source_version >= 1'),
        CheckConstraint("provider_id IN ('nps_redwood', 'nasa_modis')"),
    )
    app_id: Mapped[str] = mapped_column(ForeignKey('domain_instances.id'))
    release_id: Mapped[str] = mapped_column(ForeignKey('domain_instance_releases.id'))
    source_id: Mapped[str] = mapped_column(ForeignKey('capabilities.id'))
    provider_id: Mapped[str] = mapped_column(String(32))
    source_hash: Mapped[str] = mapped_column(String(64))
    source_version: Mapped[int] = mapped_column(Integer)
    bound: Mapped[bool] = mapped_column(Boolean)
    version: Mapped[int] = mapped_column(Integer)
    actor_id: Mapped[str] = mapped_column(ForeignKey('users.id'))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Binding(Contract):
    bound: StrictBool
    version: int = Field(strict=True, ge=0, le=2147483647)


def _grants(p, app_id):
    return select(IndustrySourceGrant).where(
        IndustrySourceGrant.workspace_id == p.workspace_id, IndustrySourceGrant.app_id == app_id)


def _matches(grant, app, cap, provider):
    return (grant.release_id == app['release_id'] and grant.provider_id == provider
            and grant.source_version == cap.version and grant.source_hash == cap.content_hash)


def _view(identity, grant, provider, available):
    info = SOURCES[provider]
    return {'source_id': identity, 'provider_id': provider, 'available': available,
            'bound': bool(grant and grant.bound), 'version': grant.version if grant else 0,
            **{key: info[key] for key in ('name', 'provider', 'kind', 'location', 'limitations')}}


@router.get('')
def references(app_id: UUID, p: P, db: DB, response: Response):
    response.headers['Cache-Control'] = 'private, no-store'
    app = load_app(db, p, str(app_id))
    # The existing raw-preview policy also covers preview.jpg.
    require_config(db, p)
    grants = {row.source_id: row for row in db.scalars(_grants(p, app['id']))}
    ids = db.scalars(select(Capability.id).where(
        Capability.workspace_id == p.workspace_id, Capability.namespace == NAMESPACE,
        Capability.name.in_(_PROVIDERS), Capability.status == 'published').order_by(Capability.name))
    items = []
    for identity in ids:
        grant = grants.get(identity)
        if p.role != 'admin' and not (grant and grant.bound):
            continue
        try:
            cap, provider = verified_cap(db, p, identity)
        except HTTPException:
            continue
        if provider not in _PROVIDERS or (grant and grant.bound and not _matches(grant, app, cap, provider)):
            continue
        items.append(_view(identity, grant, provider, True))
        grants.pop(identity, None)
    # An expired or unpublished source must remain revocable.
    if p.role == 'admin':
        items.extend(_view(row.source_id, row, row.provider_id, False)
                     for row in grants.values() if row.bound)
    return items


@router.put('/{source_id}')
def change_binding(app_id: UUID, source_id: UUID, body: Binding, p: P, db: DB):
    require(p, 'admin')
    # Serialize initial grants as well as updates. Revocation remains possible
    # after archiving a material or disabling a source or a staff account.
    scoped(db, DomainInstance, str(app_id), p, True)
    app = load_app(db, p, str(app_id), for_write=body.bound)
    _lock_actor(db, p)
    ensure_current_principal(db, p)
    identity = str(source_id)
    row = db.scalar(_grants(p, app['id']).where(
        IndustrySourceGrant.source_id == identity).with_for_update())
    if (row.version if row else 0) != body.version or bool(row and row.bound) == body.bound:
        raise HTTPException(409, _CHANGED)
    if body.bound:
        scoped(db, Capability, identity, p, True)
        cap, provider = verified_cap(db, p, identity)
        if provider not in _PROVIDERS:
            raise HTTPException(422, '请选择已发布的公开摄像头静帧或卫星影像。')
        if not row:
            row = IndustrySourceGrant(workspace_id=p.workspace_id, app_id=app['id'],
                                      source_id=identity, version=0)
            db.add(row)
        row.release_id, row.provider_id = app['release_id'], provider
        row.source_hash, row.source_version = cap.content_hash, cap.version
    row.bound, row.actor_id, row.updated_at = body.bound, p.user_id, now()
    row.version += 1
    result = {'source_id': row.source_id, 'bound': row.bound, 'version': row.version}
    audit(db, p, 'industry.reference.changed', app['id'],
          {**result, 'release_id': row.release_id, 'source_version': row.source_version})
    db.commit()
    return result


def _permission(db, p, app_id, identity, *, after=False):
    ensure_current_principal(db, p)
    app = load_app(db, p, app_id)
    require_config(db, p)
    query = _grants(p, app_id).where(IndustrySourceGrant.source_id == identity)
    grant = db.scalar(query.with_for_update(read=True) if after else query)
    if not grant or not grant.bound:
        raise HTTPException(404, _MISSING)
    cap, provider = verified_cap(db, p, identity)
    if provider not in _PROVIDERS or not _matches(grant, app, cap, provider):
        raise HTTPException(409, _CHANGED)
    return provider, grant.id, grant.version, grant.release_id


def _image_request(provider, day, z, x, y):
    # Neither a URL, a task field nor client-provided headers can pass through.
    if provider == 'nps_redwood':
        if any(v is not None for v in (day, z, x, y)):
            raise HTTPException(422, '摄像头仅可查看当前公开画面。')
        return 'https://www.nps.gov/webcams-redw/Jed_Smith.jpg', 'snapshot', {}
    today = now().date()
    try:
        selected = date.fromisoformat(day) if day is not None else today - timedelta(days=2)
        if (day is not None and selected.isoformat() != day) or not date(2000, 1, 1) <= selected <= today:
            raise ValueError
    except ValueError:
        raise HTTPException(422, '请核对卫星影像日期。') from None
    zoom = 9 if z is None else z
    size = 2**zoom
    if x is None and y is None:
        x = int((117.65 + 180) / 360 * size)
        y = int((1 - asinh(tan(radians(24.51))) / pi) * size / 2)
    if x is None or y is None or not 0 <= x < size or not 0 <= y < size:
        raise HTTPException(422, '请核对卫星影像范围。')
    url = ('https://gibs.earthdata.nasa.gov/wmts/epsg3857/best/MODIS_Terra_CorrectedReflectance_TrueColor/'
           f'default/{selected}/GoogleMapsCompatible_Level9/{zoom}/{y}/{x}.jpg')
    return url, 'satellite', {'X-Requested-Date-UTC': selected.isoformat()}


@router.get('/{source_id}/preview.jpg')
def preview(app_id: UUID, source_id: UUID, p: P, db: DB,
            day: str | None = Query(None, alias='date', max_length=10),
            z: int | None = Query(None, ge=0, le=9), x: int | None = None, y: int | None = None):
    args = (db, p, str(app_id), str(source_id))
    before = _permission(*args)
    url, kind, headers = _image_request(before[0], day, z, x, y)
    # Release database resources during network I/O, then read fresh authority.
    db.rollback()
    from .daily_frame_quality_v233 import inspect_image
    image = remote_image(url, kind)
    visual = inspect_image(image.body, 'image/jpeg')['visual']
    headers['X-Reference-Quality'] = ','.join(visual['candidates']) if visual else 'unverified'
    headers['X-Reference-Retrieved-At'] = now().isoformat()
    if before != _permission(*args, after=True):
        raise HTTPException(409, _CHANGED)
    for name in ('X-Source-Last-Modified', 'X-Image-Date-UTC'):
        value = image.headers.get(name, '')
        if value and value.isascii() and value.isprintable():
            headers[name] = value
    return Response(image.body, media_type='image/jpeg', headers={
        **headers, 'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff',
        'Cross-Origin-Resource-Policy': 'same-origin'})

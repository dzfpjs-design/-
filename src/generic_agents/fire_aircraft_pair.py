"""Two photographs for one flight observation. A pair never produces a finding."""
import base64
import hashlib
import io
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import HTTPException, Response
from PIL import Image, ImageOps
from pydantic import AwareDatetime, Field, field_validator
from sqlalchemy import ForeignKey, LargeBinary, String, UniqueConstraint, select
from sqlalchemy.orm import Mapped, mapped_column

from .contracts import Contract, digest
from .models import Base, Row, Scoped, now
from . import fire_radiometry as radiometry
from . import fire_pair_registration as alignment

MAX_IMAGE = 1_048_576
MAX_BODY = 2_830_000


class FlightImages(Row, Scoped, Base):
    __tablename__ = 'fire_flight_images'
    __table_args__ = (UniqueConstraint('order_id', 'receipt'),)
    order_id: Mapped[str] = mapped_column(ForeignKey('industry_aircraft_orders.id'))
    receipt: Mapped[str] = mapped_column(String(64))
    visible: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    thermal: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)


class Images(Contract):
    source: Literal['onboard']
    visible_at: AwareDatetime
    thermal_at: AwareDatetime
    visible: str = Field(max_length=1_398_104, repr=False)
    thermal: str = Field(max_length=1_398_104, repr=False)
    thermal_format: radiometry.ThermalFormat | None = None
    registration: alignment.Exposure | None = None

    @field_validator('visible_at', 'thermal_at', mode='before')
    @classmethod
    def require_time_zone(cls, value):
        if not isinstance(value, str) or 'T' not in value:
            raise ValueError('请提供含时区的拍摄时间。')
        return value

    def decode(self):
        try:
            times = [t.astimezone(timezone.utc) for t in (self.visible_at, self.thermal_at)]
            if abs(times[0] - times[1]) > timedelta(seconds=1):
                raise ValueError
            raw = [base64.b64decode(s, validate=True) for s in (self.visible, self.thermal)]
            if any(len(b) > MAX_IMAGE for b in raw) or raw[0] == raw[1]:
                raise ValueError
            visible = _pixels(raw[0])
            if self.thermal_format:
                radiometry.raster(raw[1])
                thermal_size = radiometry.SIZE
            else:
                thermal = _pixels(raw[1])
                thermal_size = thermal.size
                if visible.tobytes() == thermal.tobytes():
                    raise ValueError
        except (ValueError, OverflowError):
            raise HTTPException(422, '请核对同次拍摄的可见光和热红外画面。') from None
        details = dict(visible_at=times[0].isoformat(), thermal_at=times[1].isoformat(),
                       visible_sha=hashlib.sha256(raw[0]).hexdigest(),
                       thermal_sha=hashlib.sha256(raw[1]).hexdigest())
        if self.thermal_format:
            details['thermal_format'] = self.thermal_format
        if self.registration:
            details.update(registration=self.registration.model_dump(mode='json'),
                           dimensions=[list(visible.size), list(thermal_size)])
        return raw, times, details


def _pixels(raw):
    # Keep original JPEGs for verification. Never return embedded GPS, thumbnails
    # or other application segments to the client.
    try:
        if not raw.endswith(b'\xff\xd9'):
            raise ValueError
        with Image.open(io.BytesIO(raw), formats=['JPEG']) as im:
            if (im.mode not in ('RGB', 'L') or min(im.size) < 128 or max(im.size) > 4096
                    or im.width * im.height > 4_194_304):
                raise ValueError
            im.load()
            out = ImageOps.exif_transpose(im).convert('RGB')
            out.info.clear()
            return out
    except (Image.DecompressionBombError, OSError, ValueError, SyntaxError, TypeError, IndexError):
        raise HTTPException(422, '回传画面不完整或格式不支持。') from None


def evidence_digest(receipt, details):
    return digest(['flight-images-v1', receipt.status, str(receipt.task_id), str(receipt.request_id),
                   receipt.device_id, receipt.route_digest, receipt.finding, details])


def registration(profile, details):
    if profile is None or 'registration' not in details:
        return None
    try:
        exposure = alignment.Exposure.model_validate(details['registration'])
        sizes = [tuple(size) for size in details['dimensions']]
        skew = datetime.fromisoformat(details['visible_at']) - datetime.fromisoformat(details['thermal_at'])
        return profile.map_pair(exposure, sizes, skew)
    except (ValueError, KeyError, TypeError, OverflowError):
        return None


def save(db, order, signature, decoded, *, receipt=None):
    raw, times, details = decoded
    data = order.data
    flight = data['flight_observation']
    if existing := flight.get('images'):
        if {k:v for k,v in existing.items() if k!='id'} != details:
            raise HTTPException(409, '已收到不同的画面。')
        saved = db.scalar(select(FlightImages).filter_by(
            workspace_id=order.workspace_id, order_id=order.id, receipt=signature).with_for_update())
        if saved:
            if saved.id != existing['id'] or saved.receipt != signature:
                raise HTTPException(409, '已存画面与回执不一致。')
            if saved.visible == raw[0] and saved.thermal == raw[1]:
                return False
            saved.visible, saved.thermal = raw
        else:
            db.add(FlightImages(id=existing['id'], workspace_id=order.workspace_id, order_id=order.id,
                                 receipt=signature, visible=raw[0], thermal=raw[1]))
        db.flush()
        return True
    if (not data.get('airborne_at') or min(times) < datetime.fromisoformat(data['airborne_at'])
            or max(times) > datetime.fromisoformat(flight['at'])
            or now() - min(times) > timedelta(minutes=2)):
        raise HTTPException(409, '拍摄时间与本次飞行不符或画面已过期。')
    item = FlightImages(workspace_id=order.workspace_id, order_id=order.id, receipt=signature,
                        visible=raw[0], thermal=raw[1])
    db.add(item)
    db.flush()
    updated = dict(flight, images=dict(id=item.id, **details))
    if 'registration' in details:
        updated['registration_receipt'] = receipt.model_dump(mode='json')
    order.data = dict(data, flight_observation=updated)
    return True


def _raw(db, order, channel):
    obs = order.data['flight_observation']
    raw = db.scalar(select(getattr(FlightImages, channel)).filter_by(
        workspace_id=order.workspace_id, order_id=order.id, receipt=obs['receipt'], id=obs['images']['id']))
    if raw and hashlib.sha256(raw).hexdigest() == obs['images'][channel + '_sha']:
        return raw


def _verified_mapping(order, service):
    from .industry_aircraft_gateway import AirborneObservation, ServiceReceipt

    flight = order.data['flight_observation']
    receipt = flight.get('registration_receipt')
    if not isinstance(receipt, dict) or digest(receipt) != flight['receipt']:
        return None
    try:
        schema = AirborneObservation if receipt.get('status') == 'observed' else ServiceReceipt
        body = schema.model_validate(receipt)
    except ValueError:
        return None
    details = {k:v for k,v in flight['images'].items() if k != 'id'}
    if (body.device_id != service.device_id or str(body.task_id) != order.task_id
            or body.route_digest != flight['route'] or body.finding != flight['finding']
            or evidence_digest(body, details) != body.evidence_digest):
        return None
    return registration(service.registration, details)


def summary(db, order, service):
    images = order.data['flight_observation']['images']
    result = {k: images[k] for k in ('id', 'visible_at', 'thermal_at')}
    if 'registration' in images:
        mapping = _verified_mapping(order, service)
        if mapping and _raw(db, order, 'visible') and _raw(db, order, 'thermal'):
            result['registration'] = mapping
    if images.get('thermal_format') and images['thermal_format'] == service.thermal_format:
        # Never reuse an old number if the underlying exposure has been lost.
        if raw := _raw(db, order, 'thermal'):
            result['thermal_reading'] = radiometry.reading(raw)
    return result


def photograph(db, p, app, row, identity, channel):
    from .fire_fusion import aircraft
    from .industry_aircraft_gateway import _link, _orders
    from .industry_fire import response_flow
    from .industry_incidents import is_smoke

    missing = HTTPException(404, '当前警情没有这张可用的画面。')
    if (row.status == 'completed' or not is_smoke(app, row.business_key) or not response_flow(app)
            or channel not in ('visible', 'thermal')):
        raise missing
    flight = aircraft(db, p, app, row)
    if not flight or flight.get('images', {}).get('id') != identity:
        raise missing
    order = db.scalar(_orders(_link(db, p, app)).filter_by(task_id=row.id))
    if not order or order.data.get('flight_observation', {}).get('images', {}).get('id') != identity:
        raise missing
    raw = _raw(db, order, channel)
    if not raw:
        raise missing
    stream = io.BytesIO()
    if channel == 'thermal' and order.data['flight_observation']['images'].get('thermal_format'):
        if 'thermal_reading' not in flight['images']:
            raise missing
        pixels = radiometry.render(raw)
    else:
        pixels = _pixels(raw)
    pixels.save(stream, format='PNG', compress_level=2)
    return Response(stream.getvalue(), media_type='image/png', headers={
        'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff',
        'Content-Security-Policy': "default-src 'none'"})

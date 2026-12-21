"""Read only the AHI windows admitted as evidence for this particular fire case."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from threading import BoundedSemaphore
from time import monotonic

from fastapi import HTTPException
from sqlalchemy import select

from . import fire_hsd, fire_hsd_transport as transport
from .contracts import digest
from .fire_infrared import event_cell, retain, _view
from .fire_thermal import assess_series, FixedHeatSource
from .industry_himawari import Himawari, HimawariReceipt as Receipt, HimawariWatch as Watch
from .instance_observation_catalog import ensure_current_principal
from .observation_integrity import CHECK_ERRORS

# Historical reads share transport limits with the live receiver. At most one
# case at a time can start a pair of transfers per server process.
_ARCHIVE = BoundedSemaphore(1)
_INTERVAL = timedelta(minutes=10)
_PRIVATE = {'Cache-Control': 'private, no-store'}


@dataclass(frozen=True)
class Window:
    key: str
    grant: str
    slot: datetime
    point: Himawari
    proof: dict
    cached: dict | None

    def label(self, location):
        return dict(key=self.key, latitude=self.point.latitude, longitude=self.point.longitude,
                    event_cell=event_cell(self.proof['pixel'], location))

    def follows(self, other):
        return (self.grant == other.grant and self.slot - other.slot == _INTERVAL
                and self.proof['pixel'] == other.proof['pixel'] and all(
                    abs(datetime.fromisoformat(self.proof[k]) - datetime.fromisoformat(other.proof[k])
                        - _INTERVAL) <= timedelta(minutes=1) for k in ('observed_at', 'observed13_at')))


def windows(db, p, readings):
    """Input must come from _check, including the original pins on closed cases.

    The authenticated source receipt was checked by _reading. Never use the
    monitor's latest observation as a substitute for the case observation.
    """
    from .industry_observation import IndustryObservationGrant as Grant
    signed = {r['observation_id']:r for r in readings if r.get('satellite_received_at')}
    if not signed:
        return {}
    query = (select(Receipt, Grant, Watch)
             .join(Grant, Grant.id == Receipt.grant_id).join(Watch, Watch.grant_id == Grant.id)
             .where(Receipt.workspace_id == p.workspace_id, Grant.workspace_id == p.workspace_id,
                    Watch.workspace_id == p.workspace_id, Receipt.observation_id.in_(signed),
                    Grant.bound.is_(True), Watch.enabled.is_(True), Grant.version == Receipt.grant_version))
    result = {}
    for receipt, grant, watch in db.execute(query):
        key = receipt.observation_id
        entry, proof = signed[key], receipt.data
        try:
            point = Himawari.model_validate(grant.data['himawari'])
            if (entry['grant_id'] != grant.id or entry['grant_version'] != grant.version
                    or watch.data['revision'] != grant.version or watch.data['binding'] != entry['binding']
                    or proof['binding'] != entry['binding'] or proof['input_hash'] != entry['input_hash']
                    or proof['observed_at'] != entry['observed_at'] or not proof.get('infrared_sha256')
                    or proof['satellite'] != 'Himawari-9' or proof['product'] != 'AHI-L1b-FLDK'
                    or proof['algorithm'] != 'ahi-thermal-1'
                    or proof['segment'] != fire_hsd.segment_number(point.latitude, point.longitude)
                    or tuple(proof['pixel']) != fire_hsd._pixel(point.latitude, point.longitude)):
                continue
            cached = next((item for item in watch.data.get('images', []) if isinstance(item, dict)
                           and item.get('observation_id') == key and digest(item) == proof['infrared_sha256']), None)
            result[key] = Window(key, grant.id, receipt.slot.astimezone(timezone.utc), point, proof, cached)
        except CHECK_ERRORS + (OverflowError, AttributeError):
            continue
    return result


def _pair(db, p, app_id, task_id, key):
    from .industry_incident_evidence import _check
    from .industry_incidents import is_smoke
    from .industry_preview import load_task_app
    from .industry_tasks import _one
    ensure_current_principal(db, p)
    app = load_task_app(db, p, app_id, task_id)
    row = _one(db, app, p, task_id)
    if is_smoke(app, row.business_key):
        basis, readings, _ = _check(db, p, app, row)
        allowed = windows(db, p, readings)
        if current := allowed.get(key):
            prior = next((other for other in allowed.values() if current.follows(other)), None)
            return current, prior, basis['token']
    raise HTTPException(404, '该事件没有这次可查看的卫星观测。', headers=_PRIVATE)


def _restore(window, deadline):
    """No user URLs, substitute slots, new observations or votes."""
    proof, point, slot = window.proof, window.point, window.slot

    def band(number):
        expected = proof[f'b{number:02}_sha256']
        data = transport.restore(slot, proof['segment'], number, expected=expected, deadline=deadline)
        if sha256(data).hexdigest() != expected:
            raise ValueError('Different satellite product')
        return data

    with ThreadPoolExecutor(2) as pool:
        bands = list(pool.map(band, (7,13)))
    sample = fire_hsd.thermal_sample(*bands, slot, 'Himawari-9', point.latitude, point.longitude)
    if (sample.observed_at.isoformat() != proof['observed_at']
            or sample.observed13_at.isoformat() != proof['observed13_at']):
        raise ValueError('Different line times')
    fixed = [FixedHeatSource(**source.model_dump()) for source in point.fixed_sources]
    result, = assess_series([sample], fixed_sources=fixed)
    copy = dict(proof)
    frame, = retain({}, sample, point, result, slot, window.key, copy)
    if copy['infrared_sha256'] != proof['infrared_sha256']:
        raise ValueError('Different image')
    return frame


def images(db, p, app_id, task_id, key):
    args = db, p, app_id, task_id, key
    current, prior, token = _pair(*args)
    first, second = current.cached, prior.cached if prior else None
    if first is None or (prior and second is None):
        # Do not hold a database connection across public archive I/O.
        db.rollback()
        if not _ARCHIVE.acquire(blocking=False):
            if first is None:
                raise HTTPException(503, '卫星影像正在读取，请稍后重试。', headers=_PRIVATE)
        else:
            try:
                deadline = monotonic()+13
                first = first or _restore(current, deadline)
                if prior and second is None:
                    second = _restore(prior, deadline)
            except (transport.NotAvailable, OSError, ValueError, ArithmeticError):
                # A previous scan may be unavailable. Never hide the selected
                # scan, and never show the previous one in its place.
                pass
            finally:
                _ARCHIVE.release()
        fresh, earlier, latest = _pair(*args)
        if latest != token or fresh.proof != current.proof:
            raise HTTPException(409, '观测已变化，请重新打开事件。', headers=_PRIVATE)
        if first is None:
            raise HTTPException(503, '暂时无法取得原时次影像，请稍后重试。', headers=_PRIVATE)
        if not prior or not earlier or earlier.proof != prior.proof:
            second = None
    return dict(evidence=token, current=_view(first), previous=_view(second) if second else None)

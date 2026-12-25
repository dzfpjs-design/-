"""Acquire only current H09 full-disk pairs. No URLs, files or clocks from clients."""
from datetime import datetime, timedelta
from hashlib import sha256
import logging
import threading
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from .contracts import digest, ObservationCreate
from .db import engine
from .fire_hsd import ObservationInterrupted, SolarInterference, segment_number, thermal_sample
from .fire_hsd_transport import fetch, NotAvailable
from .fire_thermal import FixedHeatSource, advance, assess_series, attributes
from .industry_automation import IndustryAutomation
from .industry_himawari import (Himawari, HimawariWatch as Watch, HimawariReceipt as Receipt,
                                prior_run, record_id, suitable)
from .industry_observation import IndustryObservationGrant as Grant, _recipients, _valid
from .industry_preview import _ACTIVE
from .industry_worker import _Authority, _authorized
from .models import DomainInstance, now, uid
from .services import audit, published, scoped

_log = logging.getLogger(__name__)
_threads = {}
_lock = threading.Lock()
_PERIOD = timedelta(minutes=10)
_AVAILABILITY = timedelta(minutes=12, seconds=5)
_LEASE = timedelta(seconds=130)


def _latest(at):
    start = at - _AVAILABILITY
    return start.replace(minute=start.minute // 10 * 10, second=0, microsecond=0)


def _claim(workspace):
    with Session(engine()) as db, db.begin():
        at = now()
        row = db.scalar(select(Watch).where(Watch.workspace_id == workspace, Watch.enabled.is_(True),
            Watch.due <= at).order_by(Watch.due, Watch.id).limit(1).with_for_update(skip_locked=True))
        if not row:
            return
        slot = _latest(at)
        if row.data.get('slot') and slot <= datetime.fromisoformat(row.data['slot']):
            row.due = datetime.fromisoformat(row.data['slot']) + _PERIOD + _AVAILABILITY
            return
        lease = uid()
        row.due = at + _LEASE
        if row.data.get('state') in ('solar', 'interrupted') and row.data.get('slot'):
            # Preserve a skipped scan recorded before last_interruption existed.
            row.data = dict(row.data, last_interruption=dict(state=row.data['state'], slot=row.data['slot']))
        row.data = dict(row.data, state='receiving', lease=lease)
        return row.id, lease, slot


def _authority(db, workspace, ticket):
    key, lease, slot = ticket
    row = db.scalar(select(Watch).filter_by(workspace_id=workspace, id=key))
    if row is None:
        raise HTTPException(409)
    grant = db.scalar(select(Grant).filter_by(workspace_id=workspace, id=row.grant_id))
    if not grant:
        raise HTTPException(409)
    p = _Authority(workspace, grant.actor_id)
    instance = scoped(db, DomainInstance, grant.app_id, p, True)
    opt = db.scalar(select(IndustryAutomation).filter_by(workspace_id=workspace,
        app_id=grant.app_id, release_id=grant.release_id).with_for_update())
    db.refresh(grant, with_for_update=True)
    db.refresh(row, with_for_update=True)
    if (not opt or not opt.enabled or instance.status != _ACTIVE
            or instance.active_release_id != grant.release_id or not row.enabled
            or row.data.get('lease') != lease or row.due <= now()
            or row.data['revision'] != grant.version or row.data['binding'] != digest(grant.data)
            or grant.actor_id != p.user_id or not grant.data.get('himawari')
            or grant.data['metric'] != 'thermal_anomaly' or not _valid(db, p, grant)
            or not suitable(db, p, grant.source_id, grant.extractor_id)):
        raise HTTPException(409)
    app = _authorized(db, p, instance, opt)
    targets = _recipients(app, grant.data)
    if not any(b['key'] in targets and (b.get('sheet') or {}).get('code') == 'smoke'
               for b in app['businesses']):
        raise HTTPException(409)
    return p, row, grant, Himawari.model_validate(grant.data['himawari'])


class Stale(Exception):
    pass


def _post(db, workspace, ticket, sample, segment, hashes):
    from .api import ingest_observation_record
    p, row, grant, point = _authority(db, workspace, ticket)
    slot = ticket[2]
    stamp = sample.observed_at
    age = (now() - stamp).total_seconds()
    if ((grant.version > 1 and slot < grant.enabled_at)
            or not 0 <= age <= min(grant.data['max_age_seconds'], 1800)
            or not slot <= stamp < slot + _PERIOD or slot != _latest(now())):
        raise Stale()
    fixed = [FixedHeatSource(**pt.model_dump()) for pt in point.fixed_sources]
    result, = assess_series([sample], fixed_sources=fixed)
    pixel = list(sample.pixel)
    # A processed/reviewable triad, not three consecutive downloads.
    support = []
    if result.get('anomaly') is True:
        count = prior_run(db, p, grant, slot, pixel, stamp, stamp13=sample.observed13_at, support=support)
        advance(result, stamp, None, count)
    zone = ZoneInfo(published(db, p, grant.source_id, 'source').data['specification'].get('timezone','UTC'))
    body = ObservationCreate(source_id=grant.source_id, entity_id=grant.entity_id,
        source_record_id=record_id(grant, slot), observed_at=stamp.isoformat(),
        business_day=stamp.astimezone(zone).date().isoformat(), extractor_id=grant.extractor_id,
        attributes=attributes(result), startup_mode='automatic')
    record = ingest_observation_record(body, p, db, commit=False, himawari=True)
    proof = dict(binding=digest(grant.data), observed_at=stamp.isoformat(),
                 observed13_at=sample.observed13_at.isoformat(), input_hash=record['data']['input_hash'],
                 b07_sha256=hashes[0], b13_sha256=hashes[1], segment=segment, pixel=pixel,
                 satellite=sample.satellite, product='AHI-L1b-FLDK', algorithm='ahi-thermal-1')
    if result.get('persistent'):
        # A continuous run shares a review key. A gap, changed grant, pixel
        # or failed predecessor starts over. Bind this key to the receipt.
        previous, obs = support[0]
        proof['episode'] = previous.data.get('episode') or (
            obs.id if obs.data['attributes'].get('persistent') else record['id'])
    from .fire_infrared import retain
    images = retain(row.data, sample, point, result, slot, record['id'], proof)
    db.add(Receipt(workspace_id=workspace, observation_id=record['id'], slot=slot,
                   grant_id=grant.id, grant_version=grant.version, data=proof))
    row.data = dict(row.data, last=record['id'], state='pending', lease=None, slot=slot.isoformat(),
                    attempts=0, images=images)
    row.due = slot + _PERIOD + _AVAILABILITY
    audit(db, p, 'industry.himawari.received', record['id'],
          dict(slot=slot.isoformat(), grant=grant.id, revision=grant.version, proof=digest(proof)))


def _failed(workspace, ticket, state):
    with Session(engine()) as db, db.begin():
        row = db.scalar(select(Watch).filter_by(id=ticket[0], workspace_id=workspace).with_for_update())
        if not row or row.data.get('lease') != ticket[1] or not row.enabled:
            return
        at = now()
        if state in ('solar','interrupted'):
            # A flagged archive cannot be fixed by re-fetching the same slot.
            # Advance the schedule without writing a receipt or clearing old evidence.
            row.due = max(at, ticket[2] + _PERIOD + _AVAILABILITY)
            row.data = dict(row.data, lease=None, state=state, attempts=0, slot=ticket[2].isoformat(),
                            last_interruption=dict(state=state, slot=ticket[2].isoformat()))
            return
        attempts = min(row.data.get('attempts', 0) + 1, 5)
        wait = min(180, 15 * 2**(attempts-1)) if state in ('waiting','retry') else 180
        row.due = max(at, min(at + timedelta(seconds=wait), ticket[2] + _PERIOD + _AVAILABILITY))
        row.data = dict(row.data, lease=None, state=state, attempts=attempts)
        if state=='waiting':
            row.data = dict(row.data, waiting_slot=ticket[2].isoformat())


def watch_once(workspace):
    ticket = _claim(workspace)
    if not ticket:
        return False
    try:
        blobs = []
        for band in (7, 13):
            # No DB locks during DNS, HTTPS, decompression or calibration.
            with Session(engine()) as db, db.begin():
                point = _authority(db, workspace, ticket)[-1]
            segment = segment_number(point.latitude, point.longitude)
            blobs.append(fetch(ticket[2], segment, band))
        sample = thermal_sample(*blobs, ticket[2], 'Himawari-9', point.latitude, point.longitude)
        hashes = [sha256(blob).hexdigest() for blob in blobs]
        with Session(engine()) as db, db.begin():
            _post(db, workspace, ticket, sample, segment, hashes)
    except NotAvailable:
        _failed(workspace, ticket, 'waiting')
    except Stale:
        _failed(workspace, ticket, 'delayed')
    except HTTPException:
        _failed(workspace, ticket, 'blocked')
    except SolarInterference:
        _failed(workspace, ticket, 'solar')
    except ObservationInterrupted:
        _failed(workspace, ticket, 'interrupted')
    except ValueError:
        _failed(workspace, ticket, 'invalid')
    except Exception as exc:
        _log.warning('Himawari intake: %s', type(exc).__name__)
        _failed(workspace, ticket, 'retry')
    return True


def kick(workspace):
    """Schedule separately from urgent alarms, with a bounded number of readers."""
    def run():
        try:
            watch_once(workspace)
        except Exception as exc:
            _log.error('Himawari scheduler: %s', type(exc).__name__)
        finally:
            with _lock:
                _threads.pop(workspace, None)

    with _lock:
        if workspace in _threads or len(_threads) >= 2:
            return
    with Session(engine()) as db:
        if not db.scalar(select(Watch.id).where(Watch.workspace_id == workspace,
                Watch.enabled.is_(True), Watch.due <= now()).limit(1)):
            return
    with _lock:
        if workspace in _threads or len(_threads) >= 2:
            return
        thread = threading.Thread(target=run, name='himawari', daemon=True)
        _threads[workspace] = thread
        try:
            thread.start()
        except BaseException:
            _threads.pop(workspace, None)
            raise
        return thread

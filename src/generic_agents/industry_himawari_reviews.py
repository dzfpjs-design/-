"""Independent H09 review inbox. Reviews never create, clear or merge fire alarms."""
from datetime import timedelta, timezone

from fastapi import HTTPException
from sqlalchemy import select

from .contracts import digest
from .industry_automation import settings_for
from .industry_himawari import HimawariReceipt as Receipt, HimawariWatch as Watch, prior_run, suitable
from .industry_observation import IndustryObservationGrant as Grant, _grants, _reading, _recipients, _valid
from .models import Audit, Observation, now
from .observation_integrity import CHECK_ERRORS
from .services import audit

_REVIEW = 'industry.himawari.review'
_CHANGED = '观测资料或复核意见已更新，请刷新后核对。'


def _utc(value):
    return value.astimezone(timezone.utc).isoformat()


def _evidence(db, p, grant, lock, *, archived=None, recent_id=None):
    """Validate the same receipt chain for display and review. Short runs are read-only."""
    query = select(Receipt, Observation).join(Observation, Observation.id == Receipt.observation_id).where(
        Receipt.workspace_id == p.workspace_id, Receipt.grant_id == grant.id,
        Receipt.grant_version == grant.version, Observation.workspace_id == p.workspace_id,
        Observation.status == 'processed')
    if archived:
        query = query.where(Observation.id == archived[-1])
    else:
        # A later pair still being processed must not make an existing prompt
        # disappear. Once processed, even a clear or invalid scan supersedes it.
        query = query.order_by(Receipt.slot.desc()).limit(1)
    pair = db.execute(query.with_for_update() if lock else query).first()
    if not pair:
        return
    receipt, last = pair
    if not archived and not 0 <= (now()-last.observed_at).total_seconds() <= min(
            1800, grant.data['max_age_seconds']):
        return
    reading = _reading(db, p, grant, last, predecessor=True)
    if (not reading or reading.get('context', {}).get('anomaly') is not True
            or receipt.data.get('satellite') != 'Himawari-9'):
        return
    persistent = reading['context']['persistent']
    if not persistent and (lock or archived or last.id != recent_id):
        return
    support = []
    count = prior_run(db, p, grant, receipt.slot, receipt.data['pixel'], last.observed_at,
                      support=support, lock=lock)
    # If a previously signed predecessor is now invalid, do not silently
    # reclassify a longer run as a fresh single reading.
    if count+1 != min(last.data['attributes']['consecutive'],3) or persistent != (count == 2):
        return
    observations = [row[1] for row in reversed(support)]+[last]
    ids = [obs.id for obs in observations]
    if archived and ids != archived:
        return
    scans = [dict(observed_at=_utc(obs.observed_at), **{
        key: obs.data['attributes'][key] for key in ('bt07_k', 'bt13_k', 'delta_k')
    }) for obs in observations]
    return dict(id=receipt.data.get('episode', last.id), ids=ids, scans=scans, received_at=_utc(last.created_at),
                **{k: last.data['attributes'][k] for k in ('latitude', 'longitude', 'uncertainty_m')})


def _item(db, p, grant, triple, lock):
    ids = triple.pop('ids')
    # The append-only decision is tied to the three observations actually
    # reviewed, not the moving window shown after the next ten-minute scan.
    vote = db.scalar(select(Audit).filter_by(workspace_id=p.workspace_id, action=_REVIEW,
                      object_id=triple['id']).order_by(Audit.created_at.desc(), Audit.id.desc()).limit(1))
    reviewed = None
    if vote and vote.data.get('grant') == grant.id and vote.data.get('revision') == grant.version:
        previous = vote.data['observations']
        try:
            reviewed = triple if ids == previous else _evidence(db, p, grant, lock, archived=previous)
        except CHECK_ERRORS:
            reviewed = None
        if reviewed and reviewed['id'] != triple['id']:
            reviewed = None
    # Keep under JS's safe integer limit. Serialize writes using the application
    # and watch locks and reject a decision made against a different page.
    version = int(digest([ids, vote.id if vote else None, bool(reviewed)])[:13], 16)
    return dict(triple, subject=grant.data['subject'], version=version,
                observed_at=triple['scans'][-1]['observed_at'],
                decision=vote.data['decision'] if reviewed else None,
                reviewed_at=_utc(vote.created_at) if reviewed else None,
                reviewed_observed_at=reviewed['scans'][-1]['observed_at'] if reviewed else None,
                reviewed_scans=reviewed['scans'] if reviewed else []), ids


def reviews(db, p, app, episode=None, body=None, *, include_recent=False):
    lock = body is not None
    query = _grants(p, app).join(Watch, Watch.grant_id == Grant.id).where(
        Watch.workspace_id == p.workspace_id, Watch.enabled.is_(True), Grant.bound.is_(True),
        Grant.data['metric'].as_string() == 'thermal_anomaly').add_columns(Watch)
    if lock:
        query = query.where(select(Receipt.id).where(
            Receipt.grant_id == Grant.id, Receipt.workspace_id == p.workspace_id,
            Receipt.grant_version == Grant.version, Receipt.observation_id == episode).exists()).with_for_update()
    items = []
    recent = []
    extra = dict(recent=recent) if include_recent and not lock else {}
    if not settings_for(db, app, p.workspace_id).enabled:
        if lock:
            raise HTTPException(409, _CHANGED)
        return dict(pending=0, items=[], **extra)
    for grant, watch in db.execute(query):
        try:
            if (not grant.data.get('himawari') or watch.data['revision'] != grant.version
                    or watch.data['binding'] != digest(grant.data) or not _recipients(app, grant.data)
                    or not _valid(db, p, grant) or not suitable(db, p, grant.source_id, grant.extractor_id)):
                continue
            recent_id = watch.data.get('last') if extra and watch.data.get('state')=='pending' else None
            triple = _evidence(db, p, grant, lock, recent_id=recent_id)
            if not triple or (lock and triple['id'] != episode):
                continue
            if len(triple['scans']) < 3:
                if recent_id and not lock and triple['id'] == recent_id:
                    triple.pop('ids')
                    recent.append(dict(triple, subject=grant.data['subject'],
                                       observed_at=triple['scans'][-1]['observed_at']))
                continue
            item, ids = _item(db, p, grant, triple, lock)
        except CHECK_ERRORS + (AttributeError, IndexError, OverflowError):
            continue
        if lock:
            if item['version'] != body.version:
                raise HTTPException(409, _CHANGED)
            audit(db, p, _REVIEW, episode, dict(grant=grant.id, revision=grant.version,
                  observations=ids, decision=body.decision, version=body.version))
            return dict(ok=True)
        items.append(item)
    if lock:
        raise HTTPException(409, _CHANGED)
    items.sort(key=lambda i: (i['decision'] is None, i['observed_at'], i['id']), reverse=True)
    recent.sort(key=lambda i: (i['observed_at'],i['id']),reverse=True)
    return dict(pending=sum(i['decision'] is None for i in items), items=items, **extra)

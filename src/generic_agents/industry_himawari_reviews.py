"""Independent H09 review inbox. Reviews never create, clear or merge fire alarms."""
from datetime import timedelta, timezone

from fastapi import HTTPException
from sqlalchemy import select

from .contracts import digest
from .fire_thermal import consecutive_pair
from .industry_automation import settings_for
from .industry_himawari import (HimawariReceipt as Receipt, HimawariWatch as Watch, interruption,
                               prior_run, status, suitable)
from .industry_observation import IndustryObservationGrant as Grant, _grants, _reading, _recipients, _valid
from .models import Audit, Observation, now
from .observation_integrity import CHECK_ERRORS
from .services import audit

_REVIEW = 'industry.himawari.review'
_CHANGED = '观测资料或复核意见已更新，请刷新后核对。'
_INTERRUPTED = {
    'possibly_obscured': '可能有云层遮挡',
    'twilight': '晨昏交界，温度变化较大',
    'insufficient_background': '可供对照的周边观测不足',
    'suspect': '本次观测无法确认热异常',
}
_SUSPECT = {
    '绝对温度与背景判读尚不一致，请复核。': '温度与周边对比结果不一致',
    '可能受太阳反射影响，请调看其他观测。': '可能有阳光反射',
    '像元位于水面，请核对岸线和反射干扰。': '可能有水面反射',
}


def _utc(value):
    return value.astimezone(timezone.utc).isoformat()


def _evidence(db, p, grant, lock, *, archived=None, recent_id=None,
              include_interrupted=False, followed_by=None, historical=False, check_outage=False):
    """Validate the same receipt chain for display and review. Short runs are read-only."""
    query = select(Receipt, Observation).join(Observation, Observation.id == Receipt.observation_id).where(
        Receipt.workspace_id == p.workspace_id, Receipt.grant_id == grant.id,
        Receipt.grant_version == grant.version, Observation.workspace_id == p.workspace_id,
        Observation.status == 'processed')
    if followed_by:
        # Never walk backwards over missing slots, or reuse historical evidence
        # as the present scan. This branch is only for a read-only comparison.
        if lock or archived or include_interrupted:
            return
        query = query.where(Receipt.slot == followed_by[0].slot - timedelta(minutes=10))
    elif archived:
        query = query.where(Observation.id == archived[-1])
    else:
        # A later pair still being processed must not make an existing prompt
        # disappear. Once processed, even a clear or invalid scan supersedes it.
        query = query.order_by(Receipt.slot.desc()).limit(1)
    pair = db.execute(query.with_for_update() if lock else query).first()
    if not pair:
        return
    receipt, last = pair
    if not archived and not (historical and followed_by) and not 0 <= (now()-last.observed_at).total_seconds() <= min(
            1800, grant.data['max_age_seconds']):
        return
    reading = _reading(db, p, grant, last, predecessor=True)
    if not reading or receipt.data.get('satellite') != 'Himawari-9':
        return
    context = reading.get('context') or {}
    quality = last.data['attributes'].get('quality')
    if (include_interrupted and not lock and not archived and last.id == recent_id
            and context.get('kind') == 'gap' and quality in _INTERRUPTED):
        previous = _evidence(db, p, grant, False, followed_by=(receipt, last))
        if previous:
            reason = _INTERRUPTED[quality]
            if quality == 'suspect':
                reason = _SUSPECT.get(last.data['attributes'].get('reason'), reason)
            return dict(previous, interrupted_at=_utc(last.observed_at), reason=reason)
        return
    if context.get('anomaly') is not True:
        return
    persistent = context['persistent']
    if followed_by:
        successor, scan = followed_by
        if ((persistent and historical) or not consecutive_pair(
                last.observed_at, receipt.data.get('observed13_at'), scan.observed_at, successor.data.get('observed13_at'))
                or any(receipt.data[k] != successor.data[k] for k in ('satellite', 'segment', 'pixel'))):
            return
        recent_id = last.id
    if not persistent and (lock or archived or (last.id != recent_id and not check_outage)):
        return
    support = []
    count = prior_run(db, p, grant, receipt.slot, receipt.data['pixel'], last.observed_at,
                      stamp13=receipt.data.get('observed13_at'), support=support, lock=lock)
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


def _after_cloud(db, p, grant, latest_id, current):
    """Compare up to two new night scans with the last short run before a cloud.

    Never extend that run or offer its readings as a current observation.
    The newest observation must still be fresh. Check every slot and receipt
    before displaying any historical context.
    """
    rows = db.execute(select(Receipt, Observation).join(
        Observation, Observation.id == Receipt.observation_id).where(
        Receipt.workspace_id == p.workspace_id, Receipt.grant_id == grant.id,
        Receipt.grant_version == grant.version, Observation.workspace_id == p.workspace_id,
        Observation.status == 'processed').order_by(Receipt.slot.desc()).limit(4)).all()
    if len(rows) < 3 or rows[0][1].id != latest_id:
        return current
    if not 0 <= (now()-rows[0][1].observed_at).total_seconds() <= min(1800, grant.data['max_age_seconds']):
        return current
    # One previous hot observation, a cloud, then one or two uninterrupted
    # scans. Ambiguous runs, missing bands or a move to a different pixel stop here.
    for n in (1, 2):
        if len(rows) <= n+1:
            break
        gap, obscured = rows[n]
        prior = rows[n+1][1]
        if (obscured.data['attributes'].get('quality') != 'possibly_obscured'
                or prior.data['attributes'].get('anomaly') is not True):
            continue
        if prior.data['attributes'].get('daylight') != 'night':
            break
        interval = rows[:n+1]
        checks = []
        for i, (receipt, obs) in enumerate(reversed(interval)):
            attributes = obs.data['attributes']
            if (attributes.get('daylight') != 'night'
                    or receipt.slot != gap.slot + timedelta(minutes=10*i)
                    or any(receipt.data[k] != gap.data[k] for k in ('satellite', 'segment', 'pixel'))):
                return current
            reading = _reading(db, p, grant, obs, predecessor=True)
            if not reading or receipt.data.get('satellite') != 'Himawari-9':
                return current
            facts = reading.get('context') or {}
            if not i:
                if facts.get('kind') != 'gap':
                    return current
                stamp, stamp13 = obs.observed_at, receipt.data.get('observed13_at')
                continue
            if not consecutive_pair(stamp, stamp13, obs.observed_at, receipt.data.get('observed13_at')):
                return current
            stamp, stamp13 = obs.observed_at, receipt.data.get('observed13_at')
            if facts.get('kind') == 'thermal' and attributes['quality'] == 'usable':
                state = 'hot' if facts['anomaly'] else 'quiet'
            elif facts.get('kind') == 'gap' and attributes['quality'] in _INTERRUPTED:
                state = 'limited'
            else:
                return current
            if state == 'hot' and (i != n or not current or current['id'] != obs.id):
                return current
            checks.append(dict(observed_at=_utc(stamp), state=state))
        previous = _evidence(db, p, grant, False, followed_by=(gap, obscured), historical=True)
        if not previous or previous['id'] != prior.id:
            return current
        interrupted_at = _utc(obscured.observed_at)
        reason = _INTERRUPTED['possibly_obscured']
        follow = dict(previous_at=_utc(prior.observed_at), interrupted_at=interrupted_at,
                      reason=reason, checks=checks)
        if checks[-1]['state'] == 'hot':
            return dict(current, follow_up=follow)
        if not current:
            return dict(previous, interrupted_at=interrupted_at, reason=reason, follow_up=follow)
        break
    return current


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


def reviews(db, p, app, episode=None, body=None, *, include_recent=False, include_interrupted=False):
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
    interrupted = []
    if extra and include_interrupted:
        extra['interrupted'] = interrupted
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
            pending = watch.data.get('state') == 'pending'
            recent_id = watch.data.get('last') if extra and pending else None
            check_outage = 'interrupted' in extra and (watch.data.get('state') in ('solar', 'interrupted')
                                                     or 'last_interruption' in watch.data)
            triple = _evidence(db, p, grant, lock, recent_id=recent_id,
                               include_interrupted=bool(recent_id and include_interrupted), check_outage=check_outage)
            if (recent_id and include_interrupted and not lock and
                    (not triple or (len(triple['scans']) == 1 and 'interrupted_at' not in triple))):
                try:
                    triple = _after_cloud(db, p, grant, recent_id, triple)
                except CHECK_ERRORS + (AttributeError, IndexError, OverflowError):
                    # A broken older receipt must never hide a fresh anomaly.
                    pass
            if not triple or (lock and triple['id'] != episode):
                continue
            # A rejected HSD pair creates no receipt. The episode ID can
            # predate its newest validated observation by several slots.
            gap = interruption(db, grant, triple['ids'][-1], watch=watch)
            if gap or ('interrupted_at' in triple and len(triple['scans']) == 3):
                if lock or 'interrupted' not in extra:
                    continue
                if len(triple['scans']) == 3:
                    history, _ = _item(db, p, grant, triple, False)
                    history.pop('version')
                else:
                    triple.pop('ids')
                    history = dict(triple, subject=grant.data['subject'],
                                   observed_at=triple['scans'][-1]['observed_at'])
                interrupted.append({**history, **(gap or {})})
                continue
            # The episode can outlive several scans. Link only to the exact
            # processed observation on the current card, never the stored vote.
            if (extra and recent_id and recent_id == triple['ids'][-1] and watch.data.get('images')
                    and 'interrupted_at' not in triple and 'follow_up' not in triple):
                try:
                    state = status(db, p, grant, True)
                    if (state.get('infrared') == recent_id
                            and state.get('observed_at') == triple['scans'][-1]['observed_at']):
                        triple['infrared'] = recent_id
                except CHECK_ERRORS + (AttributeError, IndexError, OverflowError):
                    # A damaged optional image must not hide the heat evidence.
                    pass
            if len(triple['scans']) < 3:
                limited = 'interrupted_at' in triple
                if recent_id and not lock and (limited or triple['id'] == recent_id):
                    triple.pop('ids')
                    bucket = interrupted if limited else recent
                    bucket.append(dict(triple, subject=grant.data['subject'],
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
    interrupted.sort(key=lambda i: (i['interrupted_at'],i['id']),reverse=True)
    return dict(pending=sum(i['decision'] is None for i in items), items=items, **extra)

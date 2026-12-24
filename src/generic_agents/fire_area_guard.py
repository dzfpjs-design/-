"""Keep a displaced view from being rebound on the next authorized read.

Only the original geometry of this authorized watch may outlive a decoder. Never
carry an image, observation, match, vote, score or receipt to the new read.
"""
from hashlib import sha256
import json


def features(state):
    names = ('locked','common') if 'locked' in state else ('features','edges','return_origin')
    return {name:state[name] for name in ('shape', *names) if name in state} | (
        {'guarded':True} if state.get('guarded') else {})


def resume(area, state, view, row):
    """The old reference can veto a new lock. Only fresh frames can clear it."""
    origin = area.get('origin')
    if not origin:
        return state, bool(area)
    if (not view or list(view.shape) != origin['shape'] or row.get('signal_missing')
            or row.get('observation_issue') == 'stale'):
        area['reconnecting'] = True
        return None, True
    if not state:
        state = dict(origin, ready=True, lost=True, last='')
        if not area.get('pending') and not area.get('reconnecting'):
            state['aligning'] = True
        else:
            area['reconnecting'] = True
        if 'locked' in origin:
            state['recent'] = []
    return state, False


def observe(area, state, row):
    if row.get('view_stable') is True:
        state.pop('aligning', None)
        if 'origin' not in area:
            area['origin'] = features(state)
        area.pop('reconnecting', None)
        area.pop('pending', None)
    elif not area and state and (state.get('lost') or state.get('guarded') or state.get('transition')):
        area['origin'] = features(state)
        area['pending'] = True
    elif state and not state.get('aligning') and (state.get('lost') or state.get('guarded') or state.get('transition')):
        area['pending'] = True


def _key(row, origin):
    data = row.data
    return sha256(json.dumps([row.workspace_id, row.id, row.channel_id, row.grant_id, row.actor_id,
        data['grant'], data['proof'], data['automation'], data['activation'],
        data['monitoring_consent'], data['models'], origin], sort_keys=True,
        separators=(',',':'), allow_nan=False).encode()).hexdigest()


def _table(row):
    from .industry_video import IndustryVideoOrigin
    return IndustryVideoOrigin, (IndustryVideoOrigin.workspace_id==row.workspace_id,
                                 IndustryVideoOrigin.watch_id==row.id)


def discard(db, row):
    if not row.data.get('fixed_area'):
        return
    from sqlalchemy import delete
    table, where = _table(row)
    db.execute(delete(table).where(*where))
    row.data = {k:v for k,v in row.data.items() if k not in ('area_hold','area_key','area_bound')}


def read(db, row):
    """Load once under the same grant and watch lock as the decoder lease."""
    from sqlalchemy import select
    data = row.data
    if data.get('fixed_area') is not True:
        # An existing authorization does not grant feature retention.
        return None
    if not data.get('activation') or data.get('area_hold')=='reset':
        return {'reset':True}
    if not data.get('area_key'):
        return {'reset':True} if data.get('area_bound') or data.get('area_hold') else {}
    try:
        table, where = _table(row)
        with db.begin_nested():
            origin = db.scalar(select(table.data).where(*where))
        if (isinstance(origin,dict) and origin and origin==features(origin)
                and _key(row, origin)==data['area_key']):
            return dict(origin=origin, pending=bool(data.get('area_hold')))
    except Exception as exc:
        _failed(exc)
    return {'reset':True}


def status(data):
    flag = data.get('area_hold')
    if flag=='reset' or (data.get('area_bound') and not data.get('area_key')):
        return 'reset'
    return 'reconnecting' if flag=='reconnecting' else None


def _failed(exc):
    import logging
    logging.getLogger(__name__).warning('Camera reference unavailable (%s)', type(exc).__name__)


def withhold(results):
    for result in results:
        result.pop('view_stable', None)
        result.pop('temporal_review', None)
        result['view_changed'] = True


def _store(db, row, area):
    origin = area['origin']
    if (not row.data.get('activation') or origin!=features(origin)
            or not origin.get('shape') or not ('locked' in origin or 'return_origin' in origin)):
        raise ValueError('Unbound camera reference')
    key = _key(row, origin)
    if row.data.get('area_bound') or row.data.get('area_key'):
        if row.data.get('area_key')!=key:
            raise ValueError('Camera reference changed')
        return
    table,_ = _table(row)
    with db.begin_nested():
        db.add(table(workspace_id=row.workspace_id,watch_id=row.id,data=origin))
        db.flush()
    row.data = dict(row.data, area_bound=True, area_key=key)


def persist(db, row, results, window):
    """Before any ranking or location evidence. A failure must not lose an alarm."""
    checked = window is not None and window.pop('area_checked', False)
    area = window.get('area') if checked else None
    has_origin = bool(row.data.get('area_bound') or row.data.get('area_key'))
    shifted = any(r.get('view_changed') or r.get('view_check')=='transition' for r in results)
    prior = row.data.get('area_hold')
    if row.data.get('fixed_area') is not True:
        # Honor the previous agreement. Never authorize a new lock after a
        # known departure if no cross-read check was approved.
        latest = row.data.get('latest') or {}
        if prior or latest.get('last_view_changed') or latest.get('view_check')=='transition':
            withhold(results)
            row.data = dict(row.data,area_hold='reset')
        elif shifted:
            row.data = dict(row.data,area_hold='reset')
        return
    if not row.data.get('activation'):
        withhold(results)
        row.data = dict(row.data,area_hold='reset')
        return
    if area is None:
        if prior or has_origin:
            withhold(results)
            row.data = dict(row.data,area_hold=prior or 'reconnecting')
        elif shifted:
            row.data = dict(row.data,area_hold='reset')
        return
    try:
        if prior=='reset' or area.get('reset'):
            raise ValueError('No original reference')
        if area.get('origin'):
            _store(db, row, area)
        elif has_origin or prior or shifted:
            raise ValueError('Missing original reference')
    except Exception as exc:
        if prior!='reset':
            _failed(exc)
        withhold(results)
        row.data = dict(row.data, area_hold='reset')
        window['area'] = {'reset':True}
        window.pop('history',None)
        return
    if area.get('pending') or area.get('reconnecting'):
        row.data = dict(row.data,area_hold='reconnecting' if area.get('reconnecting') else 'pending')
    elif prior:
        row.data = {k:v for k,v in row.data.items() if k!='area_hold'}

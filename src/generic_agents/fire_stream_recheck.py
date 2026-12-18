"""One operator-requested result from an already authorised continuous camera."""
from datetime import datetime, timedelta

from .fire_notice import marker
from .services import audit


def begin(data, at):
    # Do not take the decoder's lease, restart the camera or reset its alarm sequence.
    return {**data, 'checked': at.isoformat(),
            'recheck': dict(state='pending', at=at.isoformat())}


def pending(data):
    return (data.get('recheck') or {}).get('state') == 'pending'


def fail(data, reason='未取得新画面，请重新复查。'):
    if pending(data):
        return {**data, 'requested':False, 'recheck':dict(state='failed', at=data['checked'], reason=reason)}
    return data


def status(data, at, lost=False):
    if pending(data) and (lost or at-datetime.fromisoformat(data['checked']) >= timedelta(minutes=1)):
        return fail(data)['recheck']
    return data.get('recheck')


def due(data, batch, at):
    """An in-flight batch may contain images from before the operator's click."""
    if status(data, at)['state'] != 'pending':
        return fail(data), False
    start = datetime.fromisoformat(data['checked'])
    return data, all(stamp > start for stamp,_ in batch)


def finish(db, p, row, grant, data, item, available, issue):
    if not available or not item.get('signal'):
        reason = ('疑似烟雾，请核对值守画面。' if item['alarm'] else
                  '画面重复，未取得新图。' if item.get('duplicate') else
                  '画面细节不足，无法判断，请调看其他机位。' if issue=='low_detail' else
                  '辅助识别不可用，请人工核对。' if issue=='auxiliary_unavailable' else
                  '画面不可用，请重新复查。')
        return fail(data, reason)
    result = {k:item[k] for k in ('at','signal','alarm','category')}
    audit(db,p,'industry.video.rechecked',item['signal'],dict(
        marker=marker(row,grant), requested=data['checked'], receipt=data['receipt'], **result))
    return {**data, 'recheck': dict(state='ready', **result)}


def retained(db, row, grant, identity):
    """Only this activation's latest completed recheck may outlive the main preview."""
    from types import SimpleNamespace
    from .industry_incidents import _frame_audit
    item = row.data.get('recheck') or {}
    if item.get('state') != 'ready' or item.get('signal') != identity:
        return False
    actor = SimpleNamespace(workspace_id=row.workspace_id, user_id=row.actor_id)
    try:
        rec = _frame_audit(db, actor, identity,'industry.video.rechecked')
        source = _frame_audit(db, actor, identity,'industry.video.frame')
        return (rec['marker'] == marker(row,grant) and rec['requested'] == row.data['checked']
                and rec['receipt'] == source['receipt'] and source['watch'] == row.id
                and all(rec[k] == item[k] for k in ('at','signal','alarm','category')))
    except (KeyError,ValueError,TypeError):
        return False

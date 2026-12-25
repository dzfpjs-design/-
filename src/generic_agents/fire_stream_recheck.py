"""One operator-requested result from an already authorised camera."""
from datetime import datetime, timedelta

from .fire_notice import marker
from .services import audit


def begin(data, at):
    # Do not take the decoder's lease, restart the camera or reset its alarm sequence.
    return {**data, 'checked': at.isoformat(),
            'recheck': dict(state='pending', at=at.isoformat())}


def _restore(data):
    # Older poll requests only carried a queue bit and the operator's clock.
    # Never infer a request from a task supplement or from a previous result.
    if (data.get('requested') and data.get('checked') and not data.get('recheck')
            and not data.get('continuous')):
        return {**data, 'recheck': dict(state='pending', at=data['checked'])}
    return data


def pending(data):
    return (data.get('recheck') or {}).get('state') == 'pending'


def fail(data, reason='未取得新画面，请重新复查。'):
    if pending(data):
        return {**data, 'requested':False, 'recheck':dict(state='failed', at=data['checked'], reason=reason)}
    return data


def refresh(data, at, lost=False):
    data = _restore(data)
    if pending(data):
        age = at - datetime.fromisoformat(data['checked'])
        if lost:
            return fail(data, '取图中断，请重新复查。')
        if not timedelta(0) <= age < timedelta(minutes=1):
            return fail(data, '复查超时，请重试。')
    return data


def status(data, at, lost=False):
    return refresh(data, at, lost).get('recheck')


def due(data, batch, at, *, poll=False):
    """Stream buffers can straddle a click. A polled read only has one chance."""
    data = refresh(data, at)
    if not pending(data):
        return data, False
    start = datetime.fromisoformat(data['checked'])
    if poll:
        # Polls take a fresh fenced lease after the click, so equal timestamps
        # are possible. Never carry a stale response over to the next read.
        if not (data.get('requested') and data.get('receipt') and batch
                and all(stamp >= start for stamp, _ in batch)):
            return fail(data), False
        return data, True
    return data, all(stamp > start for stamp,_ in batch)


def aligning(data, window, results):
    """Keep the same live request during the fixed-view guard's short relock.

    The guard controls the alignment deadline. Do not restart the operator's
    clock or turn the pending request into a new poll on another lease.
    """
    if (not pending(data) or not data.get('continuous') or data.get('requested')
            or not data.get('fixed_area') or not data.get('area_bound')
            or data.get('area_hold') or not window or not results):
        return False
    history = window.get('history') or {}
    pose = history.get('backdrop') or {}
    if (not window.get('segment') or not window.get('batch') or history.get('batch')!=window['batch']
            or not (window.get('area') or {}).get('origin') or not pose.get('ready')
            or results[0].get('view_check')!='unconfirmed'):
        return False
    stable = False
    for r in results:
        if (r.get('visibility')!='detail' or r.get('alarm') is not False or r.get('view_changed')
                or r.get('signal_missing') or r.get('comparison_failed')
                or r.get('observation_issue') not in (None,'single_frame','secondary_repeat')):
            return False
        if r.get('view_stable') is True and not r.get('view_check'):
            stable = True
        elif stable or r.get('view_check')!='unconfirmed':
            return False
    # A batch containing both the last unverified image and the recovered
    # view must never supply an answer. Wait for a wholly fresh batch.
    if stable:
        return bool(history.get('stable_tail') and not pose.get('lost'))
    return bool(pose.get('aligning') and pose.get('lost'))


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

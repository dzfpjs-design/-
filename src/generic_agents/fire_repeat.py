"""Keep adjacent oscillations on one unacknowledged camera alert, with every original."""
from datetime import datetime, timedelta

from .fire_watch_focus import auxiliary
from .fire_visibility import breaks_view
from .smoke_regions import distinct
from .smoke_sequence import _aligned, _box, _unit


def _wide(value):
    box = _box(value)
    if box and .15 <= (box[2]-box[0]) * (box[3]-box[1]) <= .5:
        return box


def advance(data, serial, stamp, result, signal):
    """Stay within one camera read. At most one weak batch may bridge two alarms."""
    prior = data.pop('repeat_track',None)
    if (serial is None or not _unit(result.get('secondary_score')) or breaks_view(result)
            or result.get('signal_missing') or result.get('other_primary')):
        return None
    box = _wide(result.get('box'))
    hot = result['alarm'] and result['category']=='broad'
    weak = not result['alarm'] and result['category']=='weak' and result['smoke_probability']>=.2
    if not box or not (hot or weak) or result.get('needs_observation'):
        return None
    # A separate compact hint makes continuity uncertain. The review floor
    # only vetoes grouping and never triggers an alarm of its own.
    if distinct(box, auxiliary(result['secondary_score'], result.get('secondary_box'), .5)):
        return None
    link = None
    if prior:
        try:
            if (prior['serial']+1==serial and prior['receipt']==data['receipt'] and prior.get('signal')
                    and (hot or not prior['weak'])
                    and timedelta(0)<stamp-datetime.fromisoformat(prior['at'])<=timedelta(seconds=3)
                    and _aligned(box,_box(prior['origin']),.5)
                    and _aligned(box,_box(prior['box']),.5)):
                data['repeat_track']={**prior,'at':stamp.isoformat(),'box':list(box),
                                      'serial':serial,'weak':weak}
                if hot and signal and prior['weak']:
                    link=prior['signal']
        except (KeyError,TypeError,ValueError,OverflowError):
            pass
    if hot and signal:
        data['repeat_track']=dict(receipt=data['receipt'],signal=signal,at=stamp.isoformat(),
                                  serial=serial,origin=prior['origin'] if link else list(box),
                                  box=list(box),weak=False)
    return link


def pending_repeat(db,p,app,row,sign,previous):
    """Only group verified overlapping receipts. An ambiguous case needs its own reminder."""
    from .industry_incidents import _camera_history, _frame_audit, _incident
    from .industry_observation import _grants, _reading, CHECK_ERRORS
    from .models import Observation
    from .services import scoped
    from .fire_notice import authenticated
    if (row.status!='pending' or row.accepted_by or row.history or row.release_id!=app['release_id']
            or row.created_by!=p.user_id or sign.get('delayed') or sign.get('supplement_request')):
        return False
    incident=_incident(db,row)
    if incident and incident.reports:
        return False
    try:
        signal = sign['signal_id']
        current = _frame_audit(db,p,signal,'industry.video.frame')
        if not previous or current.get('repeat_of')!=previous:
            return False
        # Consecutive pairs may overlap while drifting away from the original
        # alarm. The task's first same-camera receipt survives reader restarts.
        first = db.scalar(_camera_history(db,p,row,sign).order_by(None)
                          .order_by(Observation.observed_at, Observation.id).limit(1))
        if not first or signal in (first,previous):
            return False
        grant=db.scalar(_grants(p,app).filter_by(id=sign['grant_id'],bound=True))
        if not grant or grant.version!=sign['grant_version']:
            return False
        entries = {}
        box = _wide(current.get('box'))
        for key in dict.fromkeys((signal,previous,first)):
            frame = current if key == signal else _frame_audit(db,p,key,'industry.video.frame')
            other = _wide(frame.get('box'))
            if (not box or not other or not _aligned(box,other,.5)
                    or frame['category']!='broad' or breaks_view(frame)
                    or frame.get('signal_missing') or frame.get('supplement_task')
                    or frame.get('picture_issue') or frame.get('other_primary')
                    or frame['watch']!=current['watch'] or frame['receipt']!=current['receipt']):
                return False
            obs = scoped(db,Observation,key,p)
            item=_reading(db,p,grant,obs)
            if (type(frame.get('segment_batch')) is not int or frame['segment_batch'] <= 0
                    or not item or not authenticated(db,p,app,grant,obs,item)):
                return False
            entries[key] = (obs.observed_at, frame['segment_batch'])
        began, origin = entries[first]
        before, last = entries[previous]
        after, end = entries[signal]
        return (began <= before < after < began + timedelta(seconds=60)
                and after-before <= timedelta(seconds=6) and origin <= last and last + 2 == end)
    except CHECK_ERRORS + (AttributeError,OverflowError):
        return False

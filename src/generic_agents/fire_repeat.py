"""Keep adjacent oscillations on one unacknowledged camera alert, with every original."""
from datetime import datetime, timedelta

from sqlalchemy import select

from .smoke_sequence import _aligned, _box


def advance(data, serial, stamp, result, signal):
    """Stay within one camera read. At most one weak batch may bridge two alarms."""
    prior = data.pop('repeat_track',None)
    if serial is None or result.get('secondary_score') is None or result.get('view_changed'):
        return None
    box = _box(result.get('box'))
    hot = result['alarm'] and result['category']=='broad'
    weak = not result['alarm'] and result['category']=='weak' and result['smoke_probability']>=.2
    if not box or not (hot or weak) or result.get('needs_observation'):
        return None
    area=(box[2]-box[0])*(box[3]-box[1])
    if not .15 <= area <= .5:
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
                                  serial=serial,origin=list(box),box=list(box),weak=False)
    return link


def pending_repeat(db,p,app,row,sign,previous):
    """Only group verified overlapping receipts. An ambiguous case needs its own reminder."""
    from .industry_incidents import _frame_audit, _incident
    from .industry_observation import _grants, _reading, CHECK_ERRORS
    from .models import Observation
    from .services import scoped
    from .fire_notice import authenticated
    if (row.status!='pending' or row.accepted_by or row.history or row.release_id!=app['release_id']
            or row.created_by!=p.user_id or sign.get('delayed')):
        return False
    incident=_incident(db,row)
    if incident and incident.reports:
        return False
    try:
        current=_frame_audit(db,p,sign['signal_id'],'industry.video.frame')
        if not previous or current.get('repeat_of')!=previous:
            return False
        old=_frame_audit(db,p,previous,'industry.video.frame')
        if (old.get('view_changed') or current.get('view_changed')
                or old['watch']!=current['watch'] or old['receipt']!=current['receipt']
                or old['category']!='broad' or current['category']!='broad'
                or old['segment_batch']+2>current['segment_batch']
                or not _aligned(_box(old['box']),_box(current['box']),.5)):
            return False
        grant=db.scalar(_grants(p,app).filter_by(id=sign['grant_id'],bound=True))
        if not grant or grant.version!=sign['grant_version']:
            return False
        before=scoped(db,Observation,previous,p)
        after=scoped(db,Observation,sign['signal_id'],p)
        if not timedelta(0)<after.observed_at-before.observed_at<timedelta(seconds=60):
            return False
        for obs in (before,after):
            item=_reading(db,p,grant,obs)
            if not item or not authenticated(db,p,app,grant,obs,item):
                return False
        return True
    except CHECK_ERRORS + (AttributeError,OverflowError):
        return False

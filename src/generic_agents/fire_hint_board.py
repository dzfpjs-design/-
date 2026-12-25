"""A bounded view of the existing review inbox. Never merges evidence or votes."""
from fastapi import HTTPException
from sqlalchemy import and_, func, or_

from . import fire_sampling
from .fire_notice import marker
from .smoke_detector import _broad
from .smoke_sequence import _box, _unit


def describe(frame, row, grant, result):
    """Record the viewing conditions at capture, not a judgement about smoke."""
    visibility = result.get('visibility')
    if (grant is None or not row.data.get('activation') or result.get('learned')
            or visibility not in ('detail','limited') or result.get('category')!='weak'
            or result.get('follow_up') or result.get('signal_missing') or result.get('view_changed')
            or fire_sampling.hide_suggestions(row,frame.observed)):
        return
    frame.data['viewing'] = dict(watch=marker(row,grant), visibility=visibility)
    if result.get('wide_hint'):
        frame.data['viewing']['wide_hint'] = result['wide_hint']


def wide_hint(frame, row, grant):
    """Only disclose a bound, pending camera-level cue. Never imply the view was fixed."""
    from .fire_hints import validate
    from .fire_wide_sequence import peak
    origin = frame.data.get('viewing')
    if (not isinstance(origin,dict) or frame.label is not None or not row.enabled
            or not isinstance(origin.get('wide_hint'),dict)):
        return None
    try:
        validate(frame)
    except HTTPException:
        return None
    info = origin['wide_hint']
    r = frame.data['features']
    if condition(frame,row,grant) != 'wide' or not peak(r) or type(info.get('count')) is not int:
        return None
    if info == {'count':1}:
        return dict(count=1)
    if (3 <= info['count'] <= 5
            and type(info.get('interval_ms')) is int and 500 <= info['interval_ms'] <= 2000):
        return dict(count=info['count'], interval_ms=info['interval_ms'])


def condition(frame,row,grant):
    origin = frame.data.get('viewing')
    if (not origin or origin.get('watch')!=marker(row,grant)
            or fire_sampling.hide_suggestions(row,frame.observed)):
        return None
    if origin.get('visibility')=='limited':
        return 'limited'
    r = frame.data['features']
    primary,secondary = r.get('smoke_probability'),r.get('secondary_score')
    if (origin.get('visibility')!='detail' or not _unit(primary) or not _unit(secondary)
            or r.get('threshold')!=.5 or primary>=.5):
        return None
    boxes = [_box(r.get(key)) for key,hit in (('box',primary>=.2),('secondary_box',secondary>=.5)) if hit]
    if any(b and not _broad(b) for b in boxes):
        return 'local'
    return 'wide' if boxes and all(_broad(b) for b in boxes) else None


def _relative(f, anchor, newer):
    # Same deterministic tie-breaker as the single-photo inbox.
    if newer:
        return or_(f.observed>anchor.observed, and_(f.observed==anchor.observed,f.id<anchor.id))
    return or_(f.observed<anchor.observed, and_(f.observed==anchor.observed,f.id>anchor.id))


def board(db, row, grant, book, anchor, newer, older, keep):
    from .fire_hints import _frames, validate, _magnifier
    from .fire_review import FireFrame as f

    if (sum(bool(v) for v in (anchor,newer,older,keep))>1
            or (keep and (len(keep)>4 or len(set(keep))!=len(keep)))):
        raise HTTPException(422,'请重新选择要查看的画面。')
    source = _frames(row,grant)
    pending = source.where(f.label.is_(None))
    changed = HTTPException(409,'画面清单已变化，请刷新。')
    if keep:
        entries = db.scalars(source.where(f.id.in_([str(v) for v in keep]))
                             .order_by(f.observed.desc(),f.id)).all()
        if len(entries)!=len(keep):
            raise changed
    else:
        query = pending
        if pivot:=anchor or newer or older:
            point = db.scalar(source.where(f.id==str(pivot)))
            if not point or (anchor and point.label is not None):
                raise changed
            side = _relative(f,point,bool(newer))
            query = pending.where(or_(side,f.id==point.id) if anchor else side)
        if newer:
            entries = list(reversed(db.scalars(query.order_by(f.observed,f.id.desc()).limit(4)).all()))
        else:
            entries = db.scalars(query.order_by(f.observed.desc(),f.id).limit(4)).all()
        if pivot and not entries:
            raise changed
    count = pending.with_only_columns(func.count(f.id))
    result = dict(subject=grant.data['subject'],version=book.version if book else 0,
                  hints=db.scalar(count),newer=0,older=0,frames=[])
    if entries:
        result['newer'] = db.scalar(count.where(_relative(f,entries[0],True)))
        result['older'] = db.scalar(count.where(_relative(f,entries[-1],False)))
    for frame in entries:
        item = dict(id=frame.id,at=frame.observed,hint=True,subject=grant.data['subject'])
        try:
            validate(frame)
        except HTTPException:
            # Keep the slot; never silently replace a damaged item with another picture.
            item['unavailable'] = True
        else:
            item['label'] = frame.label
            if frame.data.get('region'):
                item['region'] = frame.data['region']
            if frame.label is None:
                if tag:=condition(frame,row,grant):
                    item['condition'] = tag
                if wide:=wide_hint(frame,row,grant):
                    item['wide_hint'] = wide
                if cue:=_magnifier(frame,row):
                    item['review_cue'] = cue
        result['frames'].append(item)
    return result

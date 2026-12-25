"""Read-only prior photographs for one unresolved camera hint. No change to alarm policy."""
from datetime import timedelta, timezone
from types import SimpleNamespace

from fastapi import HTTPException
from sqlalchemy import select

from . import fire_hint_pair, fire_hints, fire_sampling
from .contracts import digest
from .fire_hint_reporting import original_reading
from .fire_history_scene import comparable, descriptor
from .fire_notice import marker
from .fire_watch_focus import auxiliary, compact
from .industry_camera_reports import _photo
from .industry_incidents import _frame_audit
from .models import Audit, now
from .observation_integrity import CHECK_ERRORS
from .smoke_sequence import _aligned, _unit

_DAY = timezone(timedelta(hours=8))
_MAX_ROWS, _MAX_PHOTOS = 64, 8
_ERRORS = CHECK_ERRORS + (AttributeError, OverflowError)


def _matches_review(db, p, watch, book, old, kind):
    revision = old.data.get('label_revision')
    region = old.data.get('region')
    if (old.label not in ('smoke','clear') or not book or type(revision) is not int
            or not 1 <= revision <= book.version or not old.data.get('reviewer')
            or (old.label=='smoke' and not compact(region))
            or (old.label=='clear' and region is not None)):
        return False
    # A later correction supersedes the prior verdict and any image links bound to it.
    receipt = db.scalar(select(Audit).where(
        Audit.workspace_id == p.workspace_id, Audit.action == 'industry.fire.review',
        Audit.data['frame'].as_string() == old.id,
        Audit.data['action'].as_string().in_(['label','hint_label']))
        .order_by(Audit.created_at.desc(), Audit.id.desc()).limit(1))
    if not receipt or receipt.actor_id != old.data['reviewer']:
        return False
    fields = dict(action=kind,request_id=receipt.object_id,frame_id=old.id,label=old.label,version=revision-1)
    if region is not None:
        fields['region'] = region
    return (receipt.data.get('watch') == watch.id and receipt.data.get('version') == revision
            and receipt.data.get('label') == old.label and receipt.data.get('action') == kind
            and receipt.data.get('region') == region
            and receipt.data.get('signature') == digest([watch.id,old.scope,fields]))


def _sampled(db,watch,frame):
    sample = fire_sampling.SpotFrame
    return (fire_sampling.hide_suggestions(watch,frame.observed) or
            db.scalar(select(sample.id).filter_by(workspace_id=frame.workspace_id,
                                                  scope=frame.scope,sha=frame.data['sha'])) is not None)


def _original(db,p,watch,grant,frame,*,alarm=False):
    actor = SimpleNamespace(workspace_id=p.workspace_id,user_id=watch.actor_id)
    source = _frame_audit(db,actor,frame.signal,'industry.video.frame')
    features = frame.data['features']
    return (grant.enabled_at <= frame.observed <= now() and not _sampled(db,watch,frame)
            and not source.get('supplement_task') and not source.get('picture_issue')
            and bool(source.get('alarm_watch')) == alarm
            and (not alarm or source.get('alarm_grant') == grant.id)
            and features['threshold'] == grant.data['threshold']
            and features['models'] == watch.data['models']
            and source.get('review_features') == digest(features)
            and original_reading(db,p,watch,grant,frame,actor,source))


def _point(old):
    # A whole-photo "smoke" does not say which location the person confirmed.
    # Never fill in a missing human location from the detector's own output.
    if old.label == 'smoke':
        return compact(old.data.get('region'))
    f = old.data['features']
    if _unit(f['smoke_probability']) and f['smoke_probability'] >= f['threshold']:
        return compact(f['box'])
    return auxiliary(f['secondary_score'],f['secondary_box'],f['threshold'])


def _load_current(db,p,watch,grant,identity):
    current,(_,raw) = fire_hints.load(db,p,watch,grant,identity)
    if (current.label is None and not current.data.get('region')
            and current.data.get('report_watch') == marker(watch,grant)
            and fire_sampling.is_admin(db,p.workspace_id,watch.actor_id)
            and not fire_sampling.hide_suggestions(watch,current.observed)):
        if 'temporal' in current.data:
            item = {}
            fire_hint_pair.decorate(db,p,watch,grant,current,item)
            cue = item.get('review_cue')
        elif current.data.get('local_location'):
            from .fire_parallel_review import magnifier
            cue = magnifier(db,p,watch,grant,current)
        else:
            cue = fire_hints._magnifier(current,watch)
        if cue and _original(db,p,watch,grant,current):
            return current,raw,cue
    raise HTTPException(409,'这张画面的复核状态已变化，请刷新。')


def _prior(db,p,watch,grant,current):
    from .fire_review import FireFrame as f, _closed
    start = current.observed - timedelta(days=30)
    end = current.observed.astimezone(_DAY).replace(hour=0,minute=0,second=0,microsecond=0)
    archived = _closed(p,grant,watch).with_only_columns(f.id)
    hints = fire_hints._frames(watch,grant).with_only_columns(f.id)
    return db.scalars(select(f).where(
        f.workspace_id == p.workspace_id, f.scope == current.scope, f.label.in_(('clear','smoke')),
        f.observed >= start, f.observed < end, f.id.in_(archived.union(hints)))
        .order_by(f.observed.desc(),f.id).limit(_MAX_ROWS+1)).all()


def lookup(db,p,watch,grant,book,identity,*,image=None):
    """Bound the search, and re-run all checks before serving an original."""
    try:
        current,raw,cue = _load_current(db,p,watch,grant,identity)
        return _compare(db,p,watch,grant,book,current,raw,cue,current.data['hint'],image)
    except HTTPException:
        raise
    except _ERRORS:
        raise HTTPException(409,'无法核对当前原图，请刷新重试。') from None


def single_area(item):
    regions = item.get('smoke_regions') or []
    if (len(regions) == 1 and regions[0]['kind']=='primary' and item.get('triggered')
            and not any(item.get(k) for k in ('review_only','supplement','delayed','picture_issue'))):
        return compact(regions[0]['box'])


def alarm_history(db,p,app,task,signal,image=None):
    """Reopen the exact active task and its area. Earlier decisions belong to admins only."""
    from .fire_alarm_areas import display
    from .fire_before_alarm import _allowed
    from .fire_review import FireFrame, _access, _scope
    from .industry_automation import IndustryAlarm
    from .industry_camera_reports import references
    from .industry_incident_evidence import _check
    from .services import require

    require(p,'admin')
    unavailable = HTTPException(404,'未找到可对照的报警原图。')
    if (not _allowed(p,app,task) or not db.scalar(select(IndustryAlarm.id).filter_by(
            workspace_id=p.workspace_id,release_id=task.release_id,task_id=task.id,signal_id=signal))):
        raise unavailable
    _,readings,changed = _check(db,p,app,task)
    candidates = [r for r in readings if r['observation_id']==signal and r['source']=='camera']
    if changed or len(candidates)!=1:
        raise unavailable
    reading, = candidates
    photo = references(db,p,task,candidates).get(signal)
    if not photo or photo.get('supplement') or reading.get('review_only') or reading.get('picture_issue'):
        raise unavailable
    cue = single_area(dict(triggered=True,**display(db,p,app,reading,photo)))
    if not cue:
        raise unavailable
    grant,watch,book = _access(db,p,app['id'],reading['grant_id'])
    current = db.scalar(select(FireFrame).filter_by(
        workspace_id=p.workspace_id,scope=_scope(watch),signal=signal))
    try:
        if (not current or current.label is not None or current.data['sha'] != photo['sha']
                or current.data['photo'] != photo['image'] or cue != _point(current)
                or fire_sampling.hide_suggestions(watch,current.observed)
                or not fire_sampling.is_admin(db,p.workspace_id,watch.actor_id)
                or not _original(db,p,watch,grant,current,alarm=True)):
            raise unavailable
        _,raw = _photo(db,p,photo['image'],photo['sha'])
        basis = digest(['active-alarm',task.id,signal,photo['sha'],cue])
        return _compare(db,p,watch,grant,book,current,raw,cue,basis,image)
    except HTTPException:
        raise
    except _ERRORS:
        raise unavailable from None


def _compare(db,p,watch,grant,book,current,raw,cue,basis,image):
    scene = descriptor(raw)
    if scene is None:
        raise HTTPException(409,'当前原图无法对照。')
    history = _prior(db,p,watch,grant,current)
    limited = len(history)>_MAX_ROWS
    dates,seen,items = set(),{current.data['sha']},[]
    requested = None
    backgrounds = set()
    remaining = _MAX_PHOTOS
    for old in history[:_MAX_ROWS]:
        day = old.observed.astimezone(_DAY).date()
        # Keep the most recent picture. Prefer a different human judgement for
        # the second picture, even when both were recorded on the same day.
        if items and old.observed >= items[0]['at']:
            continue
        if items and old.label == items[0]['label'] and (day in dates or len(items)==2):
            continue
        try:
            if old.data['sha'] in seen:
                continue
            box = _point(old)
            if not box or not _aligned(cue,box,.4):
                continue
            if remaining == 0:
                limited = True
                break
            remaining -= 1
            hint = 'hint' in old.data
            if hint:
                fire_hints.validate(old)
            if (not _matches_review(db,p,watch,book,old,'hint_label' if hint else 'label')
                    or not _original(db,p,watch,grant,old,alarm=not hint)):
                limited = True
                continue
            _,prior = _photo(db,p,old.data['photo'],old.data['sha'])
            other = descriptor(prior)
            if not comparable(scene,other,cue,box) or other[2] in backgrounds:
                continue
            token = digest(['hint-history-2',p.workspace_id,p.user_id,marker(watch,grant),
                            current.id,basis,old.id,old.data['sha'],old.data['label_revision'],old.label,box])
            if image == token:
                requested = prior
            entry = dict(at=old.observed,box=box,image=token,label=old.label)
            if len(items)==2:
                items[1] = entry
            else:
                items.append(entry)
            backgrounds.add(other[2])
            dates.add(day)
            seen.add(old.data['sha'])
            if len(items)==2 and items[0]['label']!=items[1]['label']:
                break
        except _ERRORS:
            limited = True
    if image is not None:
        if requested is not None and any(item['image']==image for item in items):
            return requested
        raise HTTPException(404,'对照画面已变化，请重新查看。')
    return dict(matches=items,limited=limited)

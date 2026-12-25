"""Human review of unassigned camera follow-ups. These are not dispatches."""
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, select

from .contracts import digest
from . import fire_hint_board, fire_hint_pair, fire_sampling
from .industry_automation import IndustryAlarm
from .industry_camera_reports import _photo
from .models import Observation
from .fire_watch_focus import auxiliary, comparable, location, review_cue


def _integrity(frame):
    fields = [frame.workspace_id, frame.scope, frame.signal, frame.observed.timestamp(),
                   frame.data['photo'], frame.data['sha'], frame.data['features'],
                   frame.data.get('model_revision'), frame.data.get('learned')]
    if 'temporal' in frame.data:
        fields.append(frame.data['temporal'])
    if 'focus' in frame.data:
        fields.append({'focus':frame.data['focus']})
    if 'review_cue' in frame.data:
        fields.append({'review_cue':frame.data['review_cue']})
    if 'opening_source' in frame.data:
        fields.append({'opening_source':frame.data['opening_source']})
    if 'pair_source' in frame.data:
        fields.append({'pair_source':frame.data['pair_source']})
    if 'viewing' in frame.data:
        fields.append({'viewing':frame.data['viewing']})
    if 'report_watch' in frame.data:
        fields.append({'report_watch':frame.data['report_watch']})
    return digest(fields)


def mark(frame, row, result, extra, *, grant=None):
    # Only new autonomous follow-ups with an explicit origin. A manually
    # requested view, a task supplement and an alarm have their own review paths.
    if (not extra and not row.data.get('requested') and frame.task_id is None and
            result.get('alarm') is False and (result.get('follow_up') or result.get('learned')
                                             or result.get('category') == 'weak')):
        if (not fire_sampling.hide_suggestions(row,frame.observed) and 'temporal' not in frame.data
                and result.get('category')=='weak' and not result.get('follow_up')
                and not result.get('learned') and row.data.get('activation')):
            box = location(result,frame.data['features']['threshold'])
            if box and not result.get('view_changed') and not result.get('comparison_failed'):
                frame.data['focus'] = dict(box=box,watch=digest([row.id,row.data['activation']]))
            elif (result.get('visibility') == 'detail'
                  and result.get('observation_issue') in (None, 'single_frame')
                  and not any(result.get(k) for k in ('signal_missing','view_changed','comparison_failed'))):
                cue = review_cue(frame.data['features'])
                if cue:
                    frame.data['review_cue'] = dict(box=cue, watch=digest([row.id,row.data['activation']]))
        fire_hint_pair.bind(frame,row,grant,result)
        fire_hint_board.describe(frame,row,grant,result)
        if grant and row.data.get('activation') and not fire_sampling.hide_suggestions(row,frame.observed):
            from .fire_notice import marker
            frame.data['report_watch'] = marker(row, grant)
        frame.data = {**frame.data, 'hint': _integrity(frame)}


def _magnifier(frame, row):
    # Reuse the signed camera overlay for the same original in review.
    # The optional magnifier must never initialize a human selection.
    focused = 'focus' in frame.data
    if focused and 'review_cue' in frame.data:
        return None
    cue = frame.data.get('focus' if focused else 'review_cue')
    if (not isinstance(cue, dict) or frame.label is not None or frame.task_id is not None
            or any(k in frame.data for k in ('temporal', 'region'))
            or frame.data.get('learned') or not row.data.get('activation')
            or cue.get('watch') != digest([row.id,row.data['activation']])
            or fire_sampling.hide_suggestions(row, frame.observed)):
        return None
    try:
        validate(frame)
    except HTTPException:
        return None
    features = frame.data['features']
    if focused:
        if features.get('follow_up') is not False:
            return None
        box = auxiliary(features.get('secondary_score'), features.get('secondary_box'), features.get('threshold'))
    else:
        box = review_cue(features)
    return box if box and box == cue.get('box') else None


def _unassigned(workspace, scopes):
    from .fire_review import FireFrame as f
    s, a, o = fire_sampling.SpotFrame, IndustryAlarm, Observation
    # Sampling takes priority even when the same capture was also queued for review.
    return select(f).join(o, o.id == f.signal).where(
        f.workspace_id == workspace, f.scope.in_(scopes), f.data['hint'].as_string().is_not(None),
        f.task_id.is_(None), o.workspace_id == workspace, o.status == 'processed',
        ~select(a.id).where(a.workspace_id == workspace, a.signal_id == f.signal).exists(),
        ~select(s.id).where(s.workspace_id == workspace, s.scope == f.scope,
                           s.sha == f.data['sha'].as_string()).exists())


def _frames(row, grant):
    from .fire_review import _scope
    return _unassigned(row.workspace_id, [_scope(row)]).where(
        Observation.source_id == grant.source_id, Observation.entity_id == grant.entity_id)


def pending_counts(db, workspace, scopes):
    from .fire_review import FireFrame as f
    if not scopes:
        return {}
    query = _unassigned(workspace, list(scopes)).where(f.label.is_(None))
    return dict(db.execute(query.with_only_columns(f.scope, func.count(f.id)).group_by(f.scope)).all())


def wide_positions(db, workspace, active, at):
    """Rank within the chronological inbox before filtering. At most one shortcut per watch."""
    from .fire_review import FireFrame as f
    from datetime import timedelta
    from sqlalchemy import tuple_
    if not active:
        return {}
    allowed = [(scope,g.source_id,g.entity_id) for scope,(_,g) in active.items()]
    order = (f.observed.desc(),f.id)
    position = func.row_number().over(partition_by=f.scope, order_by=order)
    eligible = (f.data['viewing']['wide_hint']['count'].as_string().is_not(None)
                & f.observed.between(at-timedelta(hours=24), at))
    newest = func.row_number().over(partition_by=(f.scope,eligible), order_by=order)
    ranked = (_unassigned(workspace,list(active)).where(f.label.is_(None))
              .where(tuple_(f.scope,Observation.source_id,Observation.entity_id).in_(allowed))
              .with_only_columns(f.id,position.label('place'),eligible.label('wide'),newest.label('priority'))
              .subquery())
    picks = (select(f,ranked.c.place).join(ranked,ranked.c.id==f.id)
             .where(ranked.c.wide,ranked.c.priority==1,f.workspace_id==workspace))
    return {frame.scope:dict(id=frame.id,position=place-1,at=frame.observed,count=wide['count'])
            for frame,place in db.execute(picks) if (wide:=fire_hint_board.wide_hint(frame,*active[frame.scope]))}


def listing(db, row, grant, view, offset, *, p=None):
    from .fire_review import FireFrame as f
    query = _frames(row, grant)
    counts = dict(db.execute(query.with_only_columns(f.label, func.count(f.id)).group_by(f.label)).all())
    pending = counts.get(None, 0)
    info = dict(hints=pending, examined=sum(counts.values())-pending, confirmed=counts.get('smoke', 0))
    states = dict(hints=f.label.is_(None), examined=f.label.is_not(None), confirmed=f.label == 'smoke')
    if view in states:
        # Fetch one extra row to preserve the same comparison at page boundaries.
        rows = db.scalars(query.where(states[view]).order_by(f.observed.desc(), f.id)
                          .offset(offset).limit(21 if view=='hints' else 20)).all()
        info['frames'] = []
        for i,frame in enumerate(rows[:20]):
            item = dict(id=frame.id, at=frame.observed, subject=grant.data['subject'],
                        label=frame.label, hint=True)
            if view == 'hints' and (wide := fire_hint_board.wide_hint(frame,row,grant)):
                item['wide_hint'] = wide
            if frame.data.get('region'):
                item['region'] = frame.data['region']
            if view == 'hints' and (cue := _magnifier(frame, row)):
                item['review_cue'] = cue
            elif view == 'hints' and frame.data.get('local_location'):
                from .fire_parallel_review import magnifier
                if cue := magnifier(db, p, row, grant, frame):
                    item['review_cue'] = cue
            if 'temporal' in frame.data:
                validate(frame)
                item['earlier'] = frame.data['temporal']['earlier']
                item['area'] = frame.data['temporal']['box']
                if 'media_interval_us' in frame.data['temporal']:
                    item['interval_ms'] = round(frame.data['temporal']['media_interval_us']/1000)
                if view=='hints':
                    fire_hint_pair.decorate(db,p,row,grant,frame,item)
            elif (view=='hints' and 'focus' in frame.data and i+1<len(rows)
                    and 'focus' in rows[i+1].data):
                prior=rows[i+1]
                try:
                    validate(frame)
                    validate(prior)
                except HTTPException:
                    # One damaged comparison must not hide other pending pictures.
                    # Both image and label endpoints still verify the full receipt.
                    pass
                else:
                    if comparable(frame,prior):
                        item['comparison']=dict(at=prior.observed,id=prior.id,
                                                box=prior.data['focus']['box'],current=frame.data['focus']['box'])
            info['frames'].append(item)
    return info


def validate(frame):
    from .fire_learning import validate_mark
    try:
        validate_mark(frame)
        if frame.data['hint'] == _integrity(frame):
            return
    except (KeyError, TypeError, ValueError):
        pass
    raise HTTPException(409, '补查画面与原记录不符，请核对。')


def load(db, p, row, grant, identity: UUID):
    from .fire_review import FireFrame as f
    frame = db.scalar(_frames(row, grant).where(f.id == str(identity)))
    if not frame:
        raise HTTPException(404, '未找到这张补查画面。')
    validate(frame)
    return frame, _photo(db, p, frame.data['photo'], frame.data['sha'])


def another_position(db,p,row,grant,last,stamp,image,result):
    """An unreviewed, authenticated automatic photo can qualify one additional poll."""
    from datetime import datetime
    from .fire_notice import marker
    from .fire_review import FireFrame
    from .fire_sparse import background,same_scene
    from .fire_watch_focus import separate_detail
    from .observation_integrity import CHECK_ERRORS
    try:
        observed = datetime.fromisoformat(last['at'])
        if (not 2<=(stamp-observed).total_seconds()<=120
                or fire_sampling.hide_suggestions(row,observed)):
            return False
        old = db.scalar(_frames(row,grant).where(FireFrame.signal==last['signal'],
                                                FireFrame.label.is_(None)))
        if not old or old.observed!=observed:
            return False
        validate(old)
        if (old.data.get('viewing')!=dict(watch=marker(row,grant),visibility='detail')
                or old.data.get('learned') or 'temporal' in old.data
                or not separate_detail(old.data['features'],result)):
            return False
        _,raw = _photo(db,p,old.data['photo'],old.data['sha'])
        return same_scene(background(raw,bounds=(1920,1080)),background(image,bounds=(1920,1080)))
    except CHECK_ERRORS:
        return False


def basis(db, row, grant):
    """Bind reviewed hints as a set. A missing row or lost hint must not erase a veto."""
    from .fire_review import FireFrame as f
    checked = _frames(row, grant).where(f.label.is_not(None)).order_by(f.id)
    proofs = []
    for frame in db.scalars(checked.execution_options(yield_per=64)):
        validate(frame)
        proofs.append([frame.id, frame.data['hint'], frame.label, frame.version])
        if frame.data.get('region'):
            proofs[-1].append(frame.data['region'])
    return digest(proofs) if proofs else None


def intact(db, row, grant, book):
    expected = book.data.get('hint_basis') if book else None
    if expected is None:
        return True  # Older scopes predate independent follow-up review.
    try:
        return expected == basis(db, row, grant)
    except HTTPException:
        return False


def challenge(db, p, row, grant, candidate, *, verify=False):
    """Veto an added false follow-up. No training or positive release credit."""
    if not candidate:
        return None
    from .fire_learning import credit, predict
    from .fire_review import FireFrame as f
    report = dict(smoke=0, clear=0, found=0, false=0, skipped=0)
    for frame in db.scalars(_frames(row, grant).where(f.label.in_(['smoke', 'clear']))
                            .execution_options(yield_per=16)):
        validate(frame)
        if verify:
            _photo(db, p, frame.data['photo'], frame.data['sha'])
        feat = frame.data['features']
        if feat.get('secondary_score') is None:
            report['skipped'] += 1
            continue
        try:
            added = predict(candidate['model'], feat)['follow_up']
            if added:
                credit(report,frame)
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise HTTPException(409, '无法核对补查结果。') from exc
        report[frame.label] += 1
    return report

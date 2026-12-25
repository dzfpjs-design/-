"""A human comparison between two alarm openings, independent of dispatch and fusion."""
from collections import Counter, defaultdict
from datetime import timedelta, timezone
from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import Field
from sqlalchemy import func, select, tuple_
from sqlalchemy.orm import aliased, load_only

from .contracts import Contract, digest
from . import fire_joint_dispatch as joint
from .fire_notice import authenticated, live_case, marker
from .industry_automation import IndustryAlarm
from .industry_camera_reports import references
from .industry_incidents import MERGE_WINDOW, is_smoke
from .industry_observation import CHECK_ERRORS, _grants, IndustryObservationGrant
from .industry_task_models import IndustryTask, IndustryTaskRequest
from .map_access import require_evidence
from .models import Audit, MediaChannel, MediaGateway, Observation, now
from .services import audit, scoped

_ACTION = 'industry.camera.compared'
_STALE = '报警记录已更新，请重新对比后再标记。'


class CameraComparison(Contract):
    request_id: UUID
    token: str = Field(pattern=r'^[0-9a-f]{64}$')
    decision: Literal['same', 'different', 'undo', 'join', 'split']


def _camera_openings(p, app_id, release_id):
    # Match only the automatic camera receipt that actually opened each case.
    # A site name, subsequent assistance photo or operator attachment cannot qualify.
    kind, opening = aliased(Audit), aliased(Audit)
    return (select(IndustryTask, Observation, kind.data.label('video'))
            .join_from(IndustryTask, IndustryAlarm, IndustryAlarm.task_id == IndustryTask.id)
            .join(Observation, Observation.id == IndustryAlarm.signal_id)
            .join(opening, opening.object_id == IndustryTask.id)
            .join(kind, kind.object_id == Observation.id)
            .where(IndustryTask.workspace_id == p.workspace_id, IndustryTask.app_id == app_id,
                   IndustryTask.release_id == release_id, IndustryTask.urgent.is_(True), live_case(IndustryTask),
                   IndustryAlarm.workspace_id == p.workspace_id, IndustryAlarm.release_id == release_id,
                   Observation.workspace_id == p.workspace_id, Observation.status == 'processed',
                   opening.workspace_id == p.workspace_id, opening.action == 'industry.alert.created',
                   opening.data['app_id'].as_string() == app_id,
                   opening.data['signal_id'].as_string() == Observation.id,
                   kind.workspace_id == p.workspace_id, kind.action == 'industry.video.frame',
                   kind.data['alarm_watch'].as_string().is_not(None)))


def _openings(p, row):
    return _camera_openings(p,row.app_id,row.release_id).where(
        IndustryTask.business_key==row.business_key, IndustryTask.subject==row.subject)


def _same_watch(first, second):
    a, b = first.video, second.video
    delta = abs(second[1].observed_at-first[1].observed_at)
    return (not a.get('signal_missing') and not b.get('signal_missing')
            and all(a.get(k) and a[k]==b.get(k) for k in ('alarm_watch','watch','alarm_grant'))
            and timedelta(0)<delta<=MERGE_WINDOW)


def _seconds(first, second):
    seconds = abs(second[1].observed_at-first[1].observed_at).total_seconds()
    return round(seconds) if seconds>=1 else 0


def _neighbours(db, p, app, row):
    if not row.urgent or not is_smoke(app, row.business_key):
        return
    require_evidence(db, p, None)
    query = _openings(p, row)
    own = db.execute(query.where(IndustryTask.id == row.id).limit(2)).all()
    if len(own) != 1:
        return
    _, signal, frame = own[0]
    if not frame.get('alarm_watch') or frame.get('signal_missing'):
        return
    same = query.where(Observation.source_id == signal.source_id, Observation.entity_id == signal.entity_id,
                       IndustryTask.created_at.between(row.created_at-MERGE_WINDOW, row.created_at+MERGE_WINDOW))
    # The first intake owns the dispatch even when the earlier picture arrives
    # second. Never skip a neighbour or bridge two different watch activations.
    for previous in (True, False):
        at = IndustryTask.created_at
        before = at < row.created_at if previous else at > row.created_at
        other = db.execute(same.where(before).order_by(at.desc() if previous else at,
                           IndustryTask.id).limit(2)).all()
        if not other or (len(other) > 1 and other[0][0].created_at == other[1][0].created_at):
            continue
        earlier, later = (other[0], own[0]) if previous else (own[0], other[0])
        if _same_watch(earlier,later):
            yield earlier, later

    # Also offer adjacent, independent camera intakes. Use intake order for
    # stable ownership; cameras can report simultaneously or arrive out of order.
    # Do not skip over an intervening alarm or replace same-camera neighbours.
    if not signal.entity_id or not signal.observed_at or frame.get('supplement_task'):
        return
    nearby = query.where(Observation.entity_id == signal.entity_id,
                          IndustryTask.created_at.between(row.created_at-MERGE_WINDOW,row.created_at+MERGE_WINDOW))
    at = tuple_(IndustryTask.created_at,IndustryTask.id)
    here = (row.created_at,row.id)
    for previous in (True,False):
        order = [k.desc() if previous else k.asc() for k in (IndustryTask.created_at,IndustryTask.id)]
        other = db.execute(nearby.where(at<here if previous else at>here).order_by(*order).limit(1)).first()
        if not other:
            continue
        _,peer,video = other
        if (peer.source_id==signal.source_id or not peer.observed_at
                or abs(signal.observed_at-peer.observed_at)>MERGE_WINDOW
                or video.get('signal_missing') or video.get('supplement_task')
                or any(not frame.get(k) or not video.get(k) or frame[k]==video[k]
                       for k in ('endpoint','watch','alarm_grant'))):
            continue
        yield (other,own[0]) if previous else (own[0],other)


def _ordering(first, second, *, precise=True):
    # Compare capture clocks only on one camera. Task creation order continues
    # to govern the dispatch primary and the response deadline.
    if first[1].source_id != second[1].source_id:
        return {}
    delta = second[1].observed_at - first[1].observed_at
    details = {'capture_reversed':True} if delta < timedelta(0) else {}
    if precise and timedelta(0) < abs(delta) < timedelta(seconds=1):
        details['camera_gap_ms'] = abs(delta).microseconds // 1000
    return details


def _last(db, p, earlier, later):
    return db.scalar(select(Audit).filter_by(workspace_id=p.workspace_id, object_id=later.id, action=_ACTION)
                     .where(Audit.data['previous'].as_string() == earlier.id)
                     .order_by(Audit.data['revision'].as_integer().desc()).limit(1))


def _decision(record):
    if record and record.data['decision'] != 'undo':
        return record.data['decision']


def _available(db, p, app, first, second, *, active=None):
    """Light check for the shortcut. Reading and writing both recheck the actual pictures."""
    from .industry_video import _row

    if first[0].status == 'completed' or second[0].status == 'completed':
        return False
    at = now()
    checked = {} if active is None else active
    for _,obs,frame in (first,second):
        grant_id = frame['alarm_grant']
        if grant_id not in checked:
            if active is not None:
                return False
            grant = db.scalar(_grants(p, app).filter_by(id=grant_id,bound=True))
            if not grant:
                return False
            checked[grant_id] = grant,_row(db,p,grant)
        grant,watch = checked[grant_id]
        if not (watch and watch.enabled and watch.id==frame['watch']
                and grant.source_id==obs.source_id and grant.entity_id==obs.entity_id
                and marker(watch,grant)==frame['alarm_watch']
                and grant.enabled_at<=obs.observed_at<=at
                and at-obs.observed_at<=timedelta(seconds=grant.data['max_age_seconds'])):
            return False
    return True


def pending_intervals(db,p,app,page,origins):
    """Batch the comparison shortcut. Never skip a signed or hidden opening."""
    from .industry_video import IndustryVideoWatch as Watch
    wanted = {task:origin[2] for task,origin in origins.items() if origin
              and origin[1]==app['release_id'] and page[task]['version']==origin[0]}
    subjects = Counter(page[t]['subject'] for t in wanted)
    names = [s for s,n in subjects.items() if n>1]
    if not names:
        return
    try:
        require_evidence(db,p,None)
    except HTTPException:
        return
    task = IndustryTask
    earliest = select(func.min(task.created_at)).where(
        task.workspace_id==p.workspace_id,task.id.in_(wanted)).scalar_subquery()
    query = _camera_openings(p,app['id'],app['release_id']).where(
        task.subject.in_(names),task.created_at>=earliest
    ).options(load_only(task.created_at,task.status,task.business_key,task.subject),
              load_only(Observation.source_id,Observation.entity_id,Observation.observed_at))
    groups = defaultdict(list)
    for entry in db.execute(query.order_by(task.created_at,task.id)):
        row,obs,_ = entry
        if is_smoke(app,row.business_key):
            groups[row.business_key,row.subject,obs.source_id,obs.entity_id].append(entry)
    if not groups:
        return
    grant = IndustryObservationGrant
    active = {g.id:(g,w) for g,w in db.execute(_grants(p,app).add_columns(Watch)
              .join(Watch,Watch.grant_id==grant.id)
              .where(grant.bound.is_(True),Watch.workspace_id==p.workspace_id,Watch.enabled.is_(True)))}
    for entries in groups.values():
        times = Counter(r.created_at for r,_,_ in entries)
        for first,second in zip(entries,entries[1:]):
            older,newer = first[0],second[0]
            if (wanted.get(older.id)!=first[1].id or wanted.get(newer.id)!=second[1].id
                    or times[older.created_at]!=1 or times[newer.created_at]!=1
                    or newer.created_at-older.created_at>MERGE_WINDOW):
                continue
            try:
                if _same_watch(first,second) and _available(db,p,app,first,second,active=active):
                    page[newer.id].update(camera_gap_seconds=_seconds(first,second),**_ordering(first,second))
            except CHECK_ERRORS + (AttributeError,OverflowError):
                continue


def attach_pairs(db, p, app, row, result, has_picture):
    # A previous determination survives expiry of the pictures. Show only
    # the task relationship, never another task's image or private draft.
    pairs = []
    try:
        for first, second in _neighbours(db, p, app, row):
            previous = row.id == second[0].id
            saved = _decision(_last(db, p, first[0], second[0]))
            if not saved and (not has_picture or not _available(db, p, app, first, second)):
                continue
            pairs.append(dict(peer=(first if previous else second)[0].id,
                              direction='previous' if previous else 'next', decision=saved,
                              **_ordering(first, second, precise=not saved),
                              **({'cross_camera':True} if first[1].source_id!=second[1].source_id else {}),
                              seconds=_seconds(first,second)))
    except HTTPException as exc:
        if exc.status_code != 403:
            raise
    if pairs:
        result['camera_pairs'] = pairs


def _picture(db, p, app, entry):
    from .industry_incident_evidence import _check

    task, obs, video = entry
    if task.status == 'completed':
        _, readings, _ = _check(db, p, app, task)
    else:
        from .industry_observation import incident_readings
        readings = incident_readings(db, p, app, task)
    item = next((v for v in readings if v['observation_id'] == obs.id), None)
    if not item or item['grant_id'] != video['alarm_grant']:
        return
    grant = db.scalar(_grants(p, app).filter_by(id=item['grant_id'], bound=True))
    if not grant or not authenticated(db, p, app, grant, obs, item):
        return
    photo = references(db, p, task, [item]).get(obs.id)
    if not photo or photo.get('signal_missing'):
        return
    # The receipt above has verified this specific watch, image and source.
    # Keep only the regions signed for this frame, never a later camera result.
    from .fire_alarm_areas import checked
    from .industry_incidents import _uncertain_view
    from .industry_video import _row
    watch = _row(db,p,grant)
    regions = checked(watch,grant,obs.id,photo,video) if watch and watch.enabled else []
    uncertain = bool(_uncertain_view(video))
    return (dict(task=task.id, frame=obs.id, observed_at=item['observed_at'],
                 **({'smoke_regions':regions} if regions else {}),
                 view_changed=uncertain,
                 **({'view_reason':'changed' if video.get('view_changed') else 'unverified'}
                    if uncertain else {})), photo['sha'])


def _view(db, p, app, first, second, current, pictures=None):
    older, newer = first[0], second[0]
    cross = first[1].source_id!=second[1].source_id
    last = _last(db, p, older, newer)
    decision = _decision(last)
    items, hashes = [], []
    if pictures is None:
        try:
            a, b = _picture(db, p, app, first), _picture(db, p, app, second)
            if a and b and a[1] != b[1]:
                items, hashes = [a[0], b[0]], [a[1], b[1]]
                if cross:
                    from .industry_supplement import _camera_name
                    from .models import Capability
                    for item,entry in zip(items,(first,second),strict=True):
                        source = scoped(db,Capability,entry[1].source_id,p)
                        name = _camera_name(source.data.get('description'))
                        if name!='同一地块的摄像头':
                            item['camera_name'] = name
        except CHECK_ERRORS + (OverflowError, AttributeError):
            # An unavailable receipt blocks a new judgement, not either alarm.
            pass
    else:
        items, hashes = pictures
    editable = bool(newer.status != 'completed' and (decision or older.status != 'completed')
                    and current(app, newer)[2]['user_id'] == p.user_id)
    token = digest([p.workspace_id, p.user_id, app['id'], newer.release_id, older.id, newer.id,
                    older.version, newer.version, first[1].id, second[1].id, items, hashes, last.id if last else None])
    result = dict(items=items, token=token, decision=decision, can_edit=editable,
                  **_ordering(first, second, precise=bool(items)),
                  **({'cross_camera':True} if cross else {}),
                  decided_at=last.created_at.astimezone(timezone.utc).isoformat() if decision else None)
    if decision == 'same':
        joint.offer(db, p, app, first, second, current, result, hashes, last)
    return result, (items, hashes)


def _lock_source(db, p, *videos):
    # Stopping a watch intentionally does not need the application lock.
    # Use the same order as the reader; reload any cached objects before checking.
    from .industry_video import IndustryVideoWatch
    def lock(model,ids):
        return {key:scoped(db,model,key,p,True) for key in sorted(set(ids))}
    grants = lock(IndustryObservationGrant,[v['alarm_grant'] for v in videos])
    watches = lock(IndustryVideoWatch,[v['watch'] for v in videos])
    for video in videos:
        watch = watches[video['watch']]
        if watch.grant_id!=grants[video['alarm_grant']].id or not watch.enabled:
            raise HTTPException(409, _STALE)
    channels = lock(MediaChannel,[w.channel_id for w in watches.values()])
    lock(MediaGateway,[c.gateway_id for c in channels.values()])


def compare(db, p, app, task, peer, current, body=None):
    # Both tasks have been checked in the same workspace, application, release
    # and business. Serialise with the ordinary task writer via the app lock.
    receipt = signature = None
    if body:
        request = str(body.request_id)
        signature = digest(['camera-comparison', task.id, peer.id, body.model_dump(mode='json')])
        receipt = db.scalar(select(IndustryTaskRequest).filter_by(workspace_id=p.workspace_id,
                            app_id=app['id'], request_id=request))
        if receipt and (receipt.actor_id != p.user_id or receipt.request_hash != signature):
            raise HTTPException(409, _STALE)
    try:
        for first, second in _neighbours(db, p, app, task):
            if peer.id in (first[0].id, second[0].id) and peer.id != task.id:
                break
        else:
            raise HTTPException(404, '未找到可对比的报警。')
    except HTTPException as exc:
        if exc.status_code in (403, 404) and (not body or body.decision == 'split'):
            recovery = joint.recovery(db, p, app, task, peer, current, body, signature, receipt)
            if recovery:
                return recovery
        raise
    if body is None or receipt:
        # A retry reads the current authorised view even when the watch has
        # since stopped. A new decision must still lock the live source.
        return _view(db, p, app, first, second, current)[0]
    if body.decision not in ('undo', 'split'):
        _lock_source(db, p, first.video, second.video)
    view, pictures = _view(db, p, app, first, second, current)
    if body.decision in ('join', 'split'):
        older, newer = first[0], second[0]
        last = _last(db, p, older, newer)
        joint.apply(db, p, app, first, second, body, view, last)
        db.add(IndustryTaskRequest(workspace_id=p.workspace_id, app_id=app['id'], task_id=newer.id,
                                   actor_id=p.user_id, request_id=request, request_hash=signature))
        result, _ = _view(db, p, app, first, second, current, pictures)
        db.commit()
        return result
    if view.get('dispatch',{}).get('state') == 'joined':
        raise HTTPException(409, '请先恢复独立处置，再更改标记。')
    if not view['can_edit']:
        raise HTTPException(403, '请由后接警任务的当前负责人核对。')
    if (body.token != view['token'] or (body.decision == 'undo') != bool(view['decision'])):
        raise HTTPException(409, _STALE)
    if body.decision != 'undo' and (not view['items'] or not _available(db, p, app, first, second)):
        raise HTTPException(409, '原图已不可用，请先核对报警记录。')
    older, newer = first[0], second[0]
    last = _last(db, p, older, newer)
    db.add(IndustryTaskRequest(workspace_id=p.workspace_id, app_id=app['id'], task_id=newer.id,
                               actor_id=p.user_id, request_id=request, request_hash=signature))
    audit(db, p, _ACTION, newer.id, dict(previous=older.id, release=newer.release_id, app=app['id'],
          frames=[first[1].id, second[1].id], images=pictures[1], decision=body.decision, request=request,
          revision=last.data['revision']+1 if last else 1, basis=body.token))
    db.flush()
    # The command holds both tasks and the source authority. No need to read
    # both full-size files again to attach the new decision timestamp.
    result, _ = _view(db, p, app, first, second, current, pictures)
    db.commit()
    return result

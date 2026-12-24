"""An operator can reuse an existing assignment for one region of a later alarm.

The link is a staffing decision. Neither alarm is acknowledged, suppressed,
moved or used as evidence by the other task. Only the original task grants
access to an image.
"""
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import aliased

from .contracts import digest
from .fire_area_match import compatible, pairs
from .fire_visibility import breaks_view
from .industry_task_models import IndustryTask, IndustryTaskRequest
from .models import Audit, Observation
from .observation_integrity import CHECK_ERRORS
from .services import audit

_ACTION = 'industry.area.reference'
_STALE = '核查安排已变化，请刷新后重新核对。'


def _tasks(row):
    return (IndustryTask.workspace_id == row.workspace_id, IndustryTask.app_id == row.app_id,
            IndustryTask.release_id == row.release_id, IndustryTask.business_key == row.business_key,
            IndustryTask.subject == row.subject, IndustryTask.urgent.is_(True))


def _open(task):
    return (task.status in ('pending', 'in_progress')
            and not any(h.get('findings', {}).get('field') == 'clear'
                        or h.get('fire_action') == 'exclude' for h in task.history))


def _adjacent(db, row, frame, *, later=False):
    from .fire_notice import live_case
    from .industry_automation import IndustryAlarm
    from .industry_incidents import VIDEO_GAP

    own = db.get(Observation, frame)
    if not own or own.workspace_id != row.workspace_id:
        return
    records = db.scalars(select(Audit).filter_by(workspace_id=row.workspace_id,
                         action='industry.video.frame',object_id=frame).limit(2)).all()
    if len(records) != 1:
        return
    current = records[0].data
    if not _available(current):
        return
    at = Observation.observed_at
    window = ((at > own.observed_at, at <= own.observed_at+VIDEO_GAP, Observation.created_at >= own.created_at)
              if later else
              (at >= own.observed_at-VIDEO_GAP, at < own.observed_at, Observation.created_at <= own.created_at))
    video = aliased(Audit)
    query = (select(IndustryTask, Observation, video).select_from(IndustryAlarm)
             .join(IndustryTask, IndustryAlarm.task_id == IndustryTask.id)
             .join(Observation, Observation.id == IndustryAlarm.signal_id)
             .join(video, video.object_id == Observation.id)
             .where(*_tasks(row), live_case(IndustryTask),
                    IndustryAlarm.workspace_id == row.workspace_id, IndustryAlarm.release_id == row.release_id,
                    Observation.workspace_id == row.workspace_id, Observation.status == 'processed',
                    Observation.entity_id == own.entity_id, Observation.source_id == own.source_id,
                    *window, video.workspace_id == row.workspace_id, video.action == 'industry.video.frame')
             .order_by(at if later else at.desc(), Observation.id).limit(7))
    prior = db.execute(query).all()
    # Only offer a unique task. A truncated, busy interval cannot prove uniqueness.
    if len(prior) > 6 or len({obs.id for _,obs,_ in prior}) != len(prior):
        return
    for earlier, obs, event in prior:
        video = event.data
        if (event.actor_id != records[0].actor_id or not _available(video)
                or any(video.get(k) != current[k] for k in ('alarm_grant','alarm_watch','watch'))):
            break
        if event.data['receipt'] == current['receipt']:
            continue
        yield earlier, obs, abs((own.observed_at-obs.observed_at).total_seconds())


def _available(video):
    return (all(video.get(k) for k in ('alarm_watch','watch','alarm_grant','receipt'))
            and not any(video.get(k) for k in ('signal_missing','supplement_task','picture_issue'))
            and not breaks_view(video))


def followup(db,p,app,child,ref,original,box):
    """Show where to look on a later, independently delivered alarm photo.

    The old box is a visual reference only, even if the newer model missed
    the region. No task receives a new vote or a permission to read a photo.
    """
    from .industry_camera_reports import references, _photo
    from .industry_incident_evidence import _check
    from .fire_alarm_areas import display
    if child.status=='completed':
        return
    try:
        next_alarm=next(_adjacent(db,child,ref['frame'],later=True),None)
        if not next_alarm:
            return
        task,obs,dt=next_alarm
        if task.status=='completed':
            return
        _,readings,changed=_check(db,p,app,task)
        reading=next((v for v in readings if v['observation_id']==obs.id),None)
        if (changed or not reading or reading.get('review_only') or reading.get('picture_issue')
                or reading['grant_id']!=ref['grant'] or reading['grant_version']!=ref['grant_version']):
            return
        photo=references(db,p,task,[reading]).get(obs.id)
        if not photo or not display(db,p,app,reading,photo).get('smoke_regions'):
            return
        if compatible(_photo(db,p,original['image'],original['sha'])[1],
                      _photo(db,p,photo['image'],photo['sha'])[1]):
            return dict(source_task_id=task.id,frame=obs.id,seconds=round(dt),
                        observed_at=reading['observed_at'],box=box)
    except CHECK_ERRORS + (AttributeError,OverflowError,IndexError):
        return


def _targets(db, p, app, parent, frame, photo, regions):
    from .fire_alarm_areas import display
    from .fire_area_dispatch import _children, _primary, _token
    from .fire_joint_dispatch import groups
    from .industry_camera_reports import references, _photo
    from .industry_incident_evidence import _check
    from .map_access import require_evidence

    require_evidence(db,p,None)
    current = [r['box'] for r in _primary(regions)]
    raw = None
    prior = list(_adjacent(db,parent,frame))
    if not prior:
        return
    joined = groups(db,p.workspace_id,parent.app_id,[parent.id,*(r.id for r,_,_ in prior)])
    if parent.id in joined:
        return
    lookup = {}
    for earlier,obs,dt in prior:
        if not _open(earlier) or earlier.id in joined:
            continue
        if earlier.id not in lookup:
            _, readings, changed = _check(db,p,app,earlier)
            lookup[earlier.id] = {} if changed else {r['observation_id']:r for r in readings}
        reading = lookup[earlier.id].get(obs.id)
        if not reading or reading.get('review_only') or reading.get('picture_issue'):
            continue
        original = references(db,p,earlier,[reading]).get(obs.id)
        if not original or original['sha']==photo['sha']:
            continue
        signed = display(db,p,app,reading,original).get('smoke_regions',[])
        before = [r['box'] for r in _primary(signed)]
        matches = [(i,j) for i,j in pairs(before,current,dt) if j>0]
        if not matches:
            continue
        if raw is None:
            raw = _photo(db,p,photo['image'],photo['sha'])[1]
        previous = _photo(db,p,original['image'],original['sha'])[1]
        if not compatible(previous,raw):
            break
        origin = _token(earlier,obs.id,original,signed)
        children = _children(db,earlier) if any(i for i,_ in matches) else {}
        for i,j in matches:
            target = earlier
            if i:
                child = (children or {}).get((obs.id,i+1))
                if not child or child[1]['token'] != origin:
                    continue
                target = child[0]
            if target.id == parent.id or not _open(target):
                continue
            yield j+1, target, origin, dict(number=i+1,source_task_id=earlier.id,frame=obs.id,
                                          box=before[i],seconds=round(dt))


def suggestions(db,p,app,parent,frame,photo,regions,token):
    from .fire_area_dispatch import _projection

    choices = {}
    try:
        for number,target,origin,detail in _targets(db,p,app,parent,frame,photo,regions):
            item = dict(**_projection(app,target),**detail)
            item['token'] = digest(['area-match-v1',p.user_id,token,number,parent.version,
                                    origin,target.id,target.version,item])
            choices.setdefault(number,{}).setdefault(target.id,item)
    except CHECK_ERRORS + (AttributeError,OverflowError,IndexError):
        # A match is optional. Its absence must not block an independent dispatch.
        return {}
    return {n:next(iter(c.values())) for n,c in choices.items() if len(c)==1}


def _events(row):
    return select(Audit).where(Audit.workspace_id==row.workspace_id,Audit.action==_ACTION)


def _stamp(row,key,number):
    return digest(['area-reference-v1',row.workspace_id,row.release_id,row.id,key,number])


def _saved(db,row,event):
    """The application-scoped command receipt binds both ends and the decision."""
    d=event.data
    try:
        if (event.object_id!=row.id or d['slot']!=_stamp(row,d['frame'],d['number'])
                or type(d['revision']) is not int or d['revision']<1
                or d['decision'] not in ('link','unlink') or d['target']==row.id):
            return False
        receipt=db.scalar(select(IndustryTaskRequest).filter_by(workspace_id=row.workspace_id,
                          app_id=row.app_id,request_id=d['request_id']))
        return (receipt is not None and receipt.task_id==d['target'] and receipt.actor_id==event.actor_id
                and receipt.request_hash==digest(['area-reference-saved-v1',row.id,d]))
    except (KeyError,TypeError,ValueError):
        return False


def latest(db,row,frame,number):
    # The application lock serializes decisions. Clock time and random UUID
    # order do not establish which action came last after a restart.
    slot=_stamp(row,frame,number)
    return db.scalar(_events(row).where(Audit.object_id==row.id,
                     Audit.data['slot'].as_string()==slot)
                     .order_by(Audit.data['revision'].desc()).limit(1))


def _undo(event, row, p):
    return digest(['undo-area-v1',p.user_id,row.version,event.id,event.data])


def selection(db,p,app,row,frame,number,token,active,event):
    from .fire_area_dispatch import _projection
    if event is None:
        return {}
    if (not _saved(db,row,event) or event.data['token']!=token
            or event.data['frame']!=frame or event.data['number']!=number):
        return None
    if event.data['decision']=='unlink':
        return {}
    target=db.scalar(select(IndustryTask).where(*_tasks(row),IndustryTask.id==event.data['target']))
    if not target:
        return None
    return dict(**_projection(app,target),linked=True,undo_token=_undo(event,row,p) if active else None)


def followups(db,p,app,row,evidence):
    from .fire_area_dispatch import _projection
    # The other alarm may be handled by a colleague. Only surface the task,
    # never its image, coordinates or observations.
    query=(_events(row).where(Audit.data['target'].as_string()==row.id,
                              Audit.data['decision'].as_string()=='link')
           .order_by(Audit.created_at.desc(),Audit.id.desc()))
    links,seen={},set()
    for event in db.scalars(query):
        slot=event.data.get('slot')
        if not isinstance(slot,str) or slot in seen:
            continue
        seen.add(slot)
        source=db.scalar(select(IndustryTask).where(*_tasks(row),IndustryTask.id==event.object_id))
        if source and _saved(db,source,event):
            current=latest(db,source,event.data['frame'],event.data['number'])
            if (current and current.data.get('target')==row.id and current.data.get('decision')=='link'
                    and _saved(db,source,current)):
                links[(source.id,event.data['number'])]=dict(number=event.data['number'],**_projection(app,source))
    if links:
        evidence['area_followups']=list(links.values())


def replay(db,p,parent,body,signature,receipt):
    event=latest(db,parent,str(body.frame),body.number)
    if (not event or event.data.get('request_id')!=str(body.request_id)
            or event.data.get('signature')!=signature or event.actor_id!=p.user_id
            or event.data.get('target')!=receipt.task_id or not _saved(db,parent,event)):
        raise HTTPException(409,_STALE)
    return _result(event.data)


def _result(data):
    flag='linked' if data['decision']=='link' else 'removed'
    return {'task_id':data['target'],'number':data['number'],flag:True}


def decide(db,p,app,parent,body,signature,source):
    key,number=str(body.frame),body.number
    event=latest(db,parent,key,number)
    existing=selection(db,p,app,parent,key,number,body.token,True,event)
    if existing is None:
        raise HTTPException(409,_STALE)
    if body.decision=='unlink':
        if not existing or body.match_token!=existing['undo_token']:
            raise HTTPException(409,_STALE)
        target=existing['task_id']
    else:
        if existing:
            raise HTTPException(409,_STALE)
        choice=suggestions(db,p,app,parent,key,*source,body.token).get(number)
        expected=match_token(choice,event)
        if body.match_token!=expected or (choice and not body.decision):
            raise HTTPException(409,_STALE)
        if body.decision!='link':
            return
        if not choice:
            raise HTTPException(409,_STALE)
        target=choice['task_id']
    data=dict(slot=_stamp(parent,key,number),target=target,number=number,frame=key,
              revision=event.data['revision']+1 if event else 1,
              token=body.token,decision=body.decision,signature=signature,request_id=str(body.request_id))
    db.add(IndustryTaskRequest(workspace_id=p.workspace_id,app_id=parent.app_id,task_id=target,
                              actor_id=p.user_id,request_id=data['request_id'],
                              request_hash=digest(['area-reference-saved-v1',parent.id,data])))
    audit(db,p,_ACTION,parent.id,data)
    db.commit()
    return _result(data)


def match_token(choice,event):
    if not choice:
        return None
    return digest([choice['token'],event.id if event else None])

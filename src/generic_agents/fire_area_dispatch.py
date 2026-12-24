"""A human can refer another primary region for its own verification.

One alarm owns the original image. A referral is a task with a scoped pointer
to that image, never an observation, a sensor vote, or a second model hit.
"""
from typing import Literal
from uuid import UUID

from fastapi import HTTPException, Response
from pydantic import Field
from sqlalchemy import select

from .contracts import Contract, digest
from . import fire_area_reuse as reuse
from .industry_task_models import IndustryIncident, IndustryTask, IndustryTaskRequest
from .models import Audit
from .observation_integrity import CHECK_ERRORS

_KEY = 'area_origin'
_ACTION = 'industry.area.dispatched'


class AreaRequest(Contract):
    request_id: UUID
    version: int = Field(strict=True,ge=1)
    frame: UUID
    number: int = Field(strict=True,ge=2,le=4)
    token: str = Field(pattern=r'^[0-9a-f]{64}$')
    decision: Literal['dispatch','link','unlink'] | None = None
    match_token: str | None = Field(default=None,pattern=r'^[0-9a-f]{64}$')


def independent_source():
    """Never correlate a time-and-subject match into a manual image referral."""
    return ~select(IndustryIncident.id).where(
        IndustryIncident.workspace_id==IndustryTask.workspace_id,
        IndustryIncident.task_id==IndustryTask.id,
        IndustryIncident.reports[0][_KEY].is_not(None)).correlate(IndustryTask).exists() & ~select(
        Audit.id).where(Audit.workspace_id==IndustryTask.workspace_id, Audit.action==_ACTION,
                        Audit.object_id==IndustryTask.id).correlate(IndustryTask).exists()


def origin(db,row):
    ref = db.scalar(select(IndustryIncident.reports[0][_KEY]).filter_by(
        workspace_id=row.workspace_id,task_id=row.id))
    if ref is None and not db.scalar(select(Audit.id).filter_by(
            workspace_id=row.workspace_id,action=_ACTION,object_id=row.id).limit(1)):
        return None
    # An incomplete link still denotes a separate task. Never turn a damaged
    # referral into a fresh source of sensor observations.
    return ref or {}


def _matches(row,ref,receipt):
    return (isinstance(ref,dict) and isinstance(receipt,dict)
            and isinstance(ref.get('task_id'),str) and isinstance(ref.get('frame'),str)
            and type(ref.get('number')) is int and 2<=ref['number']<=4
            and receipt.get('parent')==ref['task_id'] and receipt.get('number')==ref['number']
            and receipt.get('app_id')==row.app_id and receipt.get('release_id')==row.release_id
            and receipt.get('source')==digest(ref))


def _primary(regions):
    return [v for v in regions if v['kind']=='primary']


def _active(app):
    return (app.get("active_release_id") or app["release_id"])==app["release_id"]


def _token(row,frame,photo,regions):
    return digest(['area-origin-v1',row.workspace_id,row.app_id,row.release_id,row.id,frame,
                   photo['image'],photo['sha'],photo['input_hash'],regions])


def _children(db, row):
    pointer = IndustryIncident.reports[0][_KEY]
    query = select(IndustryTask,pointer,Audit.data).select_from(IndustryTask).outerjoin(
        IndustryIncident,(IndustryIncident.task_id==IndustryTask.id) &
        (IndustryIncident.workspace_id==row.workspace_id)).outerjoin(
        Audit,(Audit.action==_ACTION) & (Audit.workspace_id==row.workspace_id) &
        (Audit.object_id==IndustryTask.id)).where(IndustryTask.workspace_id==row.workspace_id,
        IndustryTask.app_id==row.app_id,IndustryTask.release_id==row.release_id,
        IndustryTask.business_key==row.business_key,
        (pointer['task_id'].as_string()==row.id) | (Audit.data['parent'].as_string()==row.id))
    result = {}
    for child, ref, receipt in db.execute(query):
        if not _matches(child,ref,receipt) or child.subject!=row.subject:
            return None
        key = ref['frame'], ref['number']
        if key in result:
            return None
        result[key] = child,ref
    return result


def _projection(app,child):
    from .industry_tasks import _current
    if child.status=='completed':
        return dict(task_id=child.id,status=child.status,step='已归档',owner=None)
    _,step,actor = _current(app,child)
    return dict(task_id=child.id,status=child.status,step=step['name'],
                owner=actor.get('username',step['agent']) if actor else step['agent'])


def _permitted(app,p,row):
    from .industry_tasks import _current
    if not (_active(app) and row.status=='in_progress' and row.accepted_by==p.user_id and row.urgent):
        return False
    actor = _current(app,row)[2]
    return bool(actor and actor['user_id']==p.user_id)


def attach(db,p,app,row,result,frames,changed):
    evidence = result['incident_evidence']
    reuse.followups(db,p,app,row,evidence)
    ref = origin(db,row)
    if ref is not None:
        if not _intact(db,row,ref):
            return
        original = _source(db,p,app,row,ref)
        area = dict(task_id=ref['task_id'],number=ref['number'],available=bool(original))
        if original:
            area.update(original[0])
            box = area['regions'][ref['number']-1]['box']
            if more := reuse.followup(db,p,app,row,ref,original[1],box):
                area['frame'] = ref['frame']
                area['followup'] = more
        evidence[_KEY] = area
        return
    eligible = [i for i in evidence['items'] if i.get('triggered') and i.get('frame') in frames
                and len(_primary(i.get('smoke_regions',())))>1]
    if not eligible:
        return
    allowed = not changed and _permitted(app,p,row)
    existing = _children(db,row)
    if existing is None:
        return
    for item in eligible:
        key,regions = item['frame'],item['smoke_regions']
        token = _token(row,key,frames[key],regions)
        active = allowed and not item.get('review_only') and not item.get('picture_issue')
        choices = None
        locations = []
        for number in range(2,len(_primary(regions))+1):
            child, ref = existing.get((key,number),(None,None))
            if child and ref['token']!=token:
                continue
            if child:
                state = _projection(app,child)
            else:
                event = reuse.latest(db,row,key,number)
                state = reuse.selection(db,p,app,row,key,number,token,active,event)
                if state is None:
                    continue
                if not state:
                    state = dict(task_id=None,status=None,step=None,owner=None)
                    if active:
                        if choices is None:
                            choices = reuse.suggestions(db,p,app,row,key,frames[key],regions,token)
                        if choice := choices.get(number):
                            state['match'] = dict(choice,token=reuse.match_token(choice,event))
            locations.append(dict(number=number,**state))
        if locations and (active or any(v['task_id'] for v in locations)):
            item['area_dispatch'] = dict(token=token if active else None,locations=locations)


def _linked(db,p,row,frame):
    from .industry_automation import IndustryAlarm
    return db.scalar(select(IndustryAlarm.id).filter_by(workspace_id=p.workspace_id,
                     release_id=row.release_id,task_id=row.id,signal_id=frame)) is not None


def _verified(db,p,app,parent,reading,number,token):
    from .fire_alarm_areas import display
    from .industry_camera_reports import references
    key = reading['observation_id']
    if (reading.get('picture_issue') or reading.get('review_only') or not _linked(db,p,parent,key)):
        return None
    photo = references(db,p,parent,[reading]).get(key)
    if not photo:
        return None
    regions = display(db,p,app,reading,photo).get('smoke_regions',[])
    if (type(number) is not int or not 2<=number<=len(_primary(regions))
            or regions[number-1]['kind']!='primary' or token!=_token(parent,key,photo,regions)):
        return None
    return photo,regions


def _intact(db,child,ref):
    receipts = db.scalars(select(Audit.data).filter_by(workspace_id=child.workspace_id,
                          action=_ACTION,object_id=child.id).limit(2)).all()
    return len(receipts)==1 and _matches(child,ref,receipts[0])


def _source(db,p,app,child,ref):
    """A historical pointer carries no authorization. Revalidate the original on every read."""
    from .industry_camera_reports import mark_missing
    from .industry_observation import _grants, _reading, _valid
    from .industry_supplement import camera_labels
    from .industry_tasks import _one
    from .models import Observation
    from .services import scoped
    if not _active(app):
        return None
    try:
        parent = _one(db,app,p,ref['task_id'])
        if (parent.id==child.id or parent.business_key!=child.business_key or
                child.subject!=parent.subject or origin(db,parent) is not None):
            return None
        grant = db.scalar(_grants(p,app).filter_by(id=ref['grant'],bound=True))
        if not grant or grant.version!=ref['grant_version'] or not _valid(db,p,grant):
            return None
        obs = scoped(db,Observation,ref['frame'],p)
        reading = _reading(db,p,grant,obs,checking=True)
        if not reading:
            return None
        mark_missing(db,p,[reading],alarms_only=False,incident=parent)
        original = _verified(db,p,app,parent,reading,ref['number'],ref['token'])
        if original:
            photo,regions = original
            names = camera_labels(db,p,[reading],{obs.id:photo})
            return dict(regions=regions,observed_at=reading['observed_at'],
                        camera_name=names.get(reading['source_id'])),photo
    except CHECK_ERRORS + (AttributeError,OverflowError,IndexError):
        return None


def photo_response(db,p,app,child):
    from .industry_camera_reports import _photo
    ref = origin(db,child)
    if not ref or not _intact(db,child,ref) or not (source := _source(db,p,app,child,ref)):
        raise HTTPException(404,'原图暂不可用，请核对机位授权。')
    item = source[1]
    photo,raw = _photo(db,p,item['image'],item['sha'])
    return Response(raw,media_type=photo.media_type,headers={'Cache-Control':'private, no-store',
                    'X-Content-Type-Options':'nosniff','Content-Security-Policy':"default-src 'none'"})


def reference_photo(db,p,app,row,frame,number,reference):
    """Never treat access to a historical photo as an active comparison grant."""
    from .industry_camera_reports import frame as read_original
    from .industry_incident_evidence import attach_evidence
    from .industry_tasks import _one
    missing = HTTPException(404,'对照画面已不可用，请刷新任务。')
    if not 2 <= number <= 4:
        raise missing
    # Recompute exactly the authorized projection, including the selected
    # location, current authority, camera session, photo receipts and view.
    evidence = attach_evidence(db,p,app,row,{}).get('incident_evidence',{})
    area = evidence.get(_KEY,{})
    if area.get('frame')==frame and area.get('number')==number:
        choice = area.get('followup')
    else:
        choice = next((item.get('match') for view in evidence.get('items',[]) if view.get('frame')==frame
                       for item in view.get('area_dispatch',{}).get('locations',[])
                       if item['number']==number),None)
    if not choice or choice['frame']!=reference:
        raise missing
    return read_original(db,p,app,_one(db,app,p,choice['source_task_id']),reference)


def dispatch(db,p,app_id,task_id,body):
    from .industry_incident_evidence import _check
    from .industry_incidents import is_smoke
    from .industry_preview import load_task_app
    from .industry_tasks import NewIndustryTask,_one,_write

    # The app lock serializes even two different submissions for the same area.
    app = load_task_app(db,p,app_id,task_id,for_write=True,task_only=True)
    parent = _one(db,app,p,task_id,lock=True)
    if not is_smoke(app,parent.business_key) or origin(db,parent) is not None:
        raise HTTPException(409,'请从原警情选择核查位置。')
    key, number = str(body.frame),body.number
    nonce = str(body.request_id)
    signature = digest(['area-dispatch-v1',task_id,body.model_dump(mode='json',exclude_none=True)])
    receipt = db.scalar(select(IndustryTaskRequest).filter_by(workspace_id=p.workspace_id,
                        app_id=app_id,request_id=nonce))
    existing = _children(db,parent)
    if existing is None:
        raise HTTPException(409,'核查记录不一致，请先核对任务清单。')
    prior = existing.get((key,number))
    if receipt:
        if body.decision in ('link','unlink'):
            if prior:
                raise HTTPException(409,'该位置已另派核查，请刷新任务。')
            return reuse.replay(db,p,parent,body,signature,receipt)
        if (receipt.actor_id!=p.user_id or receipt.request_hash!=signature or
                not prior or prior[0].id!=receipt.task_id or prior[1]['token']!=body.token):
            raise HTTPException(409,'此请求已用于其他操作，请刷新任务。')
        return dict(task_id=receipt.task_id,number=number)
    if not _permitted(app,p,parent):
        raise HTTPException(403,'请由已签收的经办人发起核查。')
    if parent.version!=body.version:
        raise HTTPException(409,'任务进度已更新，请重新核对。')
    _,readings,changed = _check(db,p,app,parent)
    reading = next((v for v in readings if v['observation_id']==key and v['source']=='camera'),None)
    source = _verified(db,p,app,parent,reading,number,body.token) if reading and not changed else None
    if not source:
        raise HTTPException(409,'报警画面或授权已变化，请刷新后重新核对。')
    if prior:
        if prior[1]['token']!=body.token or body.decision in ('link','unlink'):
            raise HTTPException(409,'该位置已有核查记录，请刷新任务。')
        db.add(IndustryTaskRequest(workspace_id=p.workspace_id,app_id=app_id,task_id=prior[0].id,
                                   actor_id=p.user_id,request_id=nonce,request_hash=signature))
        db.commit()
        return dict(task_id=prior[0].id,number=number)
    if reviewed := reuse.decide(db,p,app,parent,body,signature,source):
        return reviewed
    pointer = dict(task_id=task_id,frame=key,number=number,token=body.token,
                   grant=reading['grant_id'],grant_version=reading['grant_version'])
    request = NewIndustryTask(request_id=body.request_id,release_id=parent.release_id,
        business_key=parent.business_key,subject=parent.subject,urgent=True,
        title=f'单独核查 · 位置 {number} · {parent.subject}'[:300],
        description=f'请核查报警画面中标记的第 {number} 处疑似烟雾，独立核实位置并反馈。')
    child = _write(db,p,app_id,request,area=pointer,area_signature=signature)
    return dict(task_id=child['id'],number=number)

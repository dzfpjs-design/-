"""Per-camera incident learning with independent spot checks and follow-up review.

Only a person looking at a particular image can label that image. A field visit
after the event may not describe what was visible minutes earlier.
Non-incident frames can veto a candidate but never grant it training credit.
"""
from datetime import datetime, timedelta
from time import monotonic
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import Field, field_validator
from sqlalchemy import DateTime, ForeignKey, String, select
from sqlalchemy.orm import Mapped, mapped_column

from .contracts import Contract, digest
from . import fire_sampling as samples, fire_hints as hints
from . import fire_review_partition as partition, fire_detail_review as details
from .fire_review_source import learning_issue
from .industry_automation import IndustryAlarm, settings_for
from .industry_camera_reports import _photo
from .industry_observation import _grants
from .industry_preview import load_app
from .industry_task_models import IndustryTask
from .industry_video import _row, _bound, eligible, permission
from .models import (Base, MediaChannel, MediaGateway, Observation, Payload, Row, Scoped, now)
from .security import Principal
from .services import audit, require, scoped
from .fire_learning import counts_as_error
from .setup_api import DB, P

router = APIRouter(prefix='/api/industry-apps/{app_id}/video-watch/{grant_id}/review')
_REPORT = ('train_positive','train_negative','holdout_positive','holdout_negative',
           'baseline_hits','candidate_hits','baseline_false','candidate_false')
# Give optional review one second per positive batch. Never queue a retrain
# or keep scanning an unbounded archive in front of the primary alarm.
_LIVE_VERIFY_SECONDS = 1.0


class FireFrame(Row, Scoped, Payload, Base):
    __tablename__ = 'industry_fire_review_frames'
    scope: Mapped[str] = mapped_column(String(64), index=True)
    signal: Mapped[str] = mapped_column(ForeignKey('observations.id'), unique=True)
    observed: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    task_id: Mapped[str | None] = mapped_column(ForeignKey('industry_tasks.id'), index=True)
    label: Mapped[str | None] = mapped_column(String(16))


class FireBook(Row, Scoped, Payload, Base):
    __tablename__ = 'industry_fire_review_books'
    scope: Mapped[str] = mapped_column(String(64), unique=True)


class Change(Contract):
    action: Literal['label','publish','rollback','restore_default','authorize','revoke','start_sampling','stop_sampling','spot_label','hint_label','detail_label','reassess']
    consent: str | None = Field(None, max_length=64)
    request_id: UUID
    frame_id: UUID | None = None
    detail_version: int | None = Field(None, ge=1, strict=True)
    label: Literal['smoke','clear','uncertain'] | None = None
    region: list[float] | None = None
    version: int = Field(ge=0, strict=True)

    @field_validator('region', mode='before')
    @classmethod
    def check_region(cls, value):
        if value is not None:
            from .fire_learning import _box
            _box(value)
        return value


def _scope(row):
    return digest([row.workspace_id,row.grant_id,row.channel_id,row.data['proof'],
                   row.data['models'],row.data['grant'],row.data['automation']])


def _features(result, row, grant):
    keys=('smoke_probability','secondary_score','box','secondary_box','support_count','follow_up')
    return dict(models=row.data['models'], threshold=grant.data['threshold'],
                **{key:result.get(key) for key in keys})


def _revisit(db,row,grant,stamp,result):
    # A requested recheck may show a faint plume missed by the normal alarm.
    # Link only to one unfinished task with a confirmed point in this view,
    # an alarm from this exact generation of this camera, and a recent frame.
    if result['alarm'] or not row.data.get('requested'):
        return None
    from types import SimpleNamespace
    from .industry_camera import coverage, task_point
    from .fire_notice import live_case
    f,a,t=FireFrame,IndustryAlarm,IndustryTask
    tasks=db.scalars(select(t).join(a,a.task_id==t.id).join(f,f.signal==a.signal_id)
        .where(t.workspace_id==row.workspace_id,t.app_id==grant.app_id,t.release_id==grant.release_id,
            live_case(t),t.status.in_(['pending','in_progress']),t.subject==grant.data['subject'],t.urgent.is_(True),
            a.workspace_id==row.workspace_id,a.release_id==grant.release_id,
            f.workspace_id==row.workspace_id,f.scope==_scope(row),
            f.observed.between(stamp-timedelta(minutes=15),stamp)).distinct().limit(2)).all()
    if len(tasks)!=1:
        return None
    point=task_point(db,SimpleNamespace(workspace_id=row.workspace_id),tasks[0])
    if coverage(grant.data.get('camera_view'),point)[0]=='inside':
        return tasks[0].id
    return None


def register(db, row, grant, signal, stamp, photo, result, extra, *, temporal=None):
    frame=FireFrame(workspace_id=row.workspace_id,scope=_scope(row),signal=signal,observed=stamp,
        task_id=extra['task_id'] if extra else _revisit(db,row,grant,stamp,result),
        data=dict(photo=photo.id,sha=photo.sha256,features=_features(result,row,grant),
                  reason=result['reason'], learned=bool(result.get('learned')),
                  model_revision=result.get('model_revision')))
    if issue := learning_issue(result):
        frame.data['picture_issue'] = issue
    if temporal:
        frame.data['temporal']=temporal
    hints.mark(frame,row,result,extra,grant=grant)
    db.add(frame)


def _book(db, row):
    return db.scalar(select(FireBook).filter_by(workspace_id=row.workspace_id,scope=_scope(row)))


def _allowed(db,book):
    return bool(book and samples.is_admin(db, book.workspace_id, book.data.get('authorized_by')))


def _review_proof(book):
    # Revoking learning must not discard evidence of independent reviews.
    return {k: book.data[k] for k in ('hint_basis', 'spot_basis') if k in book.data}


def stop_learning(db,row):
    book=_book(db,row)
    if book:
        book.data=_review_proof(book)
        book.version+=1


def _training_intact(db,row,grant,book,active,*,live=False):
    """Reconstruct the release proof from current sources without fitting a model."""
    deadline=monotonic()+_LIVE_VERIFY_SECONDS if live else None
    try:
        # A failed optional lookup must not abort the worker transaction.
        with db.begin_nested():
            if live and (not hints.intact(db,row,grant,book) or not samples.intact(db,row,book,verify=True)):
                return False
            if 'active_digest' in book.data and digest(active)!=book.data['active_digest']:
                return False
            p=Principal(book.data['authorized_by'],row.workspace_id,'admin','')
            _,_,supported=_evaluate(db,p,grant,row,active['revision'],verify=True,
                                    active=active,support_only=True,deadline=deadline)
            return supported and (deadline is None or monotonic()<deadline)
    except Exception:
        return False


def boost(db, row, grant, results):
    """A review ranker cannot lower scores, suppress alarms or open an incident."""
    book=_book(db,row)
    if not book or not partition.current(active:=book.data.get('active')) or not _allowed(db,book):
        return
    checked=False
    from .fire_learning import predict
    for entry in results:
        if (entry.get('alarm') or entry.get('follow_up') or entry.get('secondary_score') is None
                or learning_issue(entry)):
            continue
        try:
            extra=predict(active['model'],_features(entry,row,grant))
        except (KeyError,TypeError,ValueError,OverflowError):
            entry['review_unavailable']=True
            continue
        if extra['follow_up']:
            # One verification per batch, and only if a learned suggestion
            # would actually reach a reviewer. No change to alarm processing.
            if not checked:
                if not _training_intact(db,row,grant,book,active,live=True):
                    entry['review_unavailable']=True
                    return
                checked=True
            entry['learned']=True
            entry['model_revision']=active['revision']
            entry['reason']='与已核实的烟雾画面特征相似，建议复核。'


def _access(db,p,app_id,grant_id,write=False):
    from .industry_video import models
    require(p,'admin')
    app=load_app(db,p,app_id,for_write=write)
    grant=db.scalar(_grants(p,app).filter_by(id=str(grant_id)))
    if not eligible(db,p,app,grant):
        raise HTTPException(409,'监测来源已变化，请重新核对。')
    row=_row(db,p,grant,lock=write)
    if not _bound(row,grant,settings_for(db,app,p.workspace_id),models()) or not row.enabled:
        raise HTTPException(409,'值守未开启或授权已变化。')
    channel=scoped(db,MediaChannel,row.channel_id,p)
    proof=permission(db,p,app,grant,channel,scoped(db,MediaGateway,channel.gateway_id,p))
    if row.data['proof']!=digest(proof):
        raise HTTPException(409,'机位授权已变化。')
    return grant,row,_book(db,row)


def _closed(p, grant, row):
    f,a,t,o=FireFrame,IndustryAlarm,IndustryTask,Observation
    # Explicitly supplemented frames belong to the requested task, even when
    # that same frame also carries an alarm in a later verification.
    from sqlalchemy import func
    # A supplementary frame can belong to a different task. Exclude the
    # actual delayed signal, irrespective of which task was archived first.
    from .fire_notice import was_delayed
    delayed=was_delayed(p.workspace_id,f.signal)
    return (select(f,t).select_from(f).join(o,o.id==f.signal)
        .outerjoin(a,(a.signal_id==f.signal)&(a.workspace_id==p.workspace_id)&(a.release_id==grant.release_id))
        .join(t,t.id==func.coalesce(f.task_id,a.task_id))
        .where(~delayed,f.scope==_scope(row),f.workspace_id==p.workspace_id,o.workspace_id==p.workspace_id,
            o.entity_id==grant.entity_id,o.source_id==grant.source_id,o.status=='processed',
            t.workspace_id==p.workspace_id,t.app_id==grant.app_id,t.release_id==grant.release_id,
            t.subject==grant.data['subject'],t.status=='completed'))


def _field(task):
    values=[e['findings']['field'] for e in task.history if e.get('findings',{}).get('field')]
    if not values:
        return '未记录现场结论'
    labels={'alarm':'发现异常','clear':'未见异常','unknown':'无法判明'}
    return ' → '.join(labels.get(v,'无法判明') for v in values)


def _image(db,p,pair):
    if pair is None:
        raise HTTPException(404,'未找到可复核的归档画面。')
    frame,_=pair
    return _photo(db,p,frame.data['photo'],frame.data['sha'])


@router.get('/hints/board')
def board(app_id: str, grant_id: UUID, p: P, db: DB, response: Response, request: Request,
          anchor: UUID|None=None, newer: UUID|None=None, older: UUID|None=None,
          keep: list[UUID]|None=Query(None,max_length=4)):
    from .fire_hint_board import board as page
    response.headers['Cache-Control']='private, no-store'
    grant,row,book=_access(db,p,app_id,grant_id)
    if any(len(request.query_params.getlist(k))>1 for k in ('anchor','older','newer')):
        raise HTTPException(422,'请重新选择要查看的画面。')
    return page(db,row,grant,book,anchor,newer,older,keep)


class HintReport(Contract):
    confirmation: str = Field(pattern=r'^[0-9a-f]{64}$')


@router.get('/hint/{frame_id}/context')
def hint_context(app_id: str, grant_id: UUID, frame_id: UUID, p: P, db: DB, response: Response):
    from .fire_hint_reporting import context
    response.headers['Cache-Control'] = 'private, no-store'
    return context(db, p, app_id, grant_id, frame_id)


@router.post('/hint/{frame_id}/report')
def report_hint(app_id: str, grant_id: UUID, frame_id: UUID, body: HintReport, p: P, db: DB):
    from .fire_hint_reporting import context
    return context(db, p, app_id, grant_id, frame_id, token=body.confirmation)


@router.get('/hint/{frame_id}/history')
def hint_history(app_id: str,grant_id: UUID,frame_id: UUID,p: P,db: DB,response: Response):
    from .fire_hint_history import lookup
    grant,row,book=_access(db,p,app_id,grant_id)
    response.headers['Cache-Control']='private, no-store'
    return lookup(db,p,row,grant,book,frame_id)


@router.get('/hint/{frame_id}/history/{image}')
def hint_history_image(app_id: str,grant_id: UUID,frame_id: UUID,image: str,p: P,db: DB):
    from .fire_hint_history import lookup
    grant,row,book=_access(db,p,app_id,grant_id)
    if len(image)!=64 or any(c not in '0123456789abcdef' for c in image):
        raise HTTPException(404,'未找到对照画面。')
    raw=lookup(db,p,row,grant,book,frame_id,image=image)
    return Response(raw,media_type='image/jpeg',headers={'Cache-Control':'private, no-store',
                    'X-Content-Type-Options':'nosniff'})


@router.get('/hint/{frame_id}')
def hint_image(app_id: str,grant_id: UUID,frame_id: UUID,p: P,db: DB):
    grant,row,_=_access(db,p,app_id,grant_id)
    _,(photo,raw)=hints.load(db,p,row,grant,frame_id)
    return Response(raw,media_type=photo.media_type,headers={'Cache-Control':'private, no-store',
                    'X-Content-Type-Options':'nosniff'})


@router.get('/detail/{frame_id}')
@router.get('/detail/{frame_id}/high')
def detail_image(app_id: str,grant_id: UUID,frame_id: UUID,p: P,db: DB,request: Request):
    grant,row,_=_access(db,p,app_id,grant_id)
    pair,raw=details.read(db,p,row,grant,frame_id)
    detail = request.url.path.endswith('/high')
    lossless = detail and pair.data['capture'].get('detail_format') == 'png'
    return Response(pair.high if detail else raw,
                    media_type='image/png' if lossless else 'image/jpeg',headers={'Cache-Control':'private, no-store',
                    'X-Content-Type-Options':'nosniff'})


@router.get('/spot/{frame_id}')
def spot_image(app_id: str,grant_id: UUID,frame_id: UUID,p: P,db: DB):
    _,row,_=_access(db,p,app_id,grant_id)
    raw=samples.original(samples.find(db,row,frame_id))
    return Response(raw,media_type='image/jpeg',headers={'Cache-Control':'private, no-store',
                    'X-Content-Type-Options':'nosniff'})


@router.get('/alarms/daily')
def daily_alarms(app_id: str, grant_id: UUID, p: P, db: DB, response: Response,
                 day: str | None = Query(None, pattern=r'^[0-9]{4}-[0-9]{2}-[0-9]{2}$'),
                 category: Literal['all','opening','merged','pending','clear','unseen'] = Query('all', alias='filter'),
                 offset: int = Query(0, ge=0)):
    from .fire_alarm_daily import daily
    response.headers['Cache-Control']='private, no-store'
    grant,row,_=_access(db,p,app_id,grant_id)
    return daily(db,p,grant,row,day,category,offset)


@router.get('/{frame_id}')
def image(app_id: str,grant_id: UUID,frame_id: UUID,p: P,db: DB):
    grant,row,_=_access(db,p,app_id,grant_id)
    photo,raw=_image(db,p,db.execute(_closed(p,grant,row).where(FireFrame.id==str(frame_id))).first())
    return Response(raw,media_type=photo.media_type,headers={'Cache-Control':'private, no-store',
                    'X-Content-Type-Options':'nosniff'})


@router.get('')
def review(app_id: str,grant_id: UUID,p: P,db: DB,response: Response,
           view: Literal['pending','reviewed','spot','checked','missed','hints','examined','confirmed','detail','detail_done']='pending',
           offset:int=Query(0,ge=0)):
    from sqlalchemy import func
    response.headers['Cache-Control']='no-store'
    grant,row,book=_access(db,p,app_id,grant_id)
    query=_closed(p,grant,row)
    counts=dict(db.execute(query.with_only_columns(FireFrame.label.is_(None),func.count(FireFrame.id))
                           .group_by(FireFrame.label.is_(None))).all())
    extra=samples.listing(db,row,grant,view,offset)
    extra.update(hints.listing(db,row,grant,view,offset,p=p))
    details.listing(db,p,row,grant,view,offset,extra)
    if 'frames' not in extra:
        entries=db.execute(query.where(FireFrame.label.is_(None) if view=='pending' else FireFrame.label.is_not(None))
                       .order_by(FireFrame.observed.desc(),FireFrame.id).offset(offset).limit(20)).all()
        from .fire_onset import availability
        available=availability(db,row,grant,entries)
        history=availability(db,row,grant,entries,history=True) if view=='reviewed' else set()
        extra['frames']=[dict(id=f.id,at=f.observed,subject=t.subject,score=f.data['features']['smoke_probability'],
                              field=_field(t),label=f.label,reason=f.data['reason'],
                              **({'onset':True} if f.signal in available else {}),
                              **({'onset_history':True} if f.signal in history and f.label=='smoke' else {}),
                              **({'region':f.data['region']} if f.data.get('region') else {})) for f,t in entries]
    learning=_allowed(db,book)
    data=partition.usable(book.data) if learning else {}
    active=data.get('active')
    candidate=data.get('candidate')
    comparison,blocked=None,True
    if samples.intact(db,row,book,verify=True):
        try:
            comparison=samples.challenge(db,row,candidate)
            blocked=counts_as_error(comparison)
        except HTTPException:
            pass
    else:
        active=None
        data={**data,'note':'抽查记录无法核对，当前使用原补查规则。'}
    try:
        lead_check=hints.challenge(db,p,row,grant,candidate)
        unsafe=counts_as_error(lead_check)
    except HTTPException:
        lead_check=None
        unsafe=True
    if not hints.intact(db,row,grant,book):
        active,lead_check,unsafe=None,None,True
        data={**data,'note':'补查记录无法核对，当前使用原补查规则。'}
    invalid_training=bool(active and not _training_intact(db,row,grant,book,active))
    if invalid_training:
        active=None
        data={**data,'note':'归档记录或原图无法核对，当前使用原补查规则。'}
    return dict(version=book.version if book else 0,pending=counts.get(True,0),reviewed=counts.get(False,0),
        active=bool(active),suspended=bool(data.get('active') and not active),learning=learning,
        previous=bool(active and data.get('history')),note=data.get('note',''),
        needs_evaluation=bool(data.get('needs_evaluation')),
        **extra,comparison=comparison,blocked_by_sample=blocked,
        hint_check=lead_check,blocked_by_hint=unsafe,
        candidate=dict(**{k:candidate['report'][k] for k in _REPORT},
                       active=bool(active and active['revision']==candidate['revision']),
                       recommended=candidate['recommended'] and not blocked and not unsafe and not invalid_training) if candidate else None)

def _example(frame):
    return dict(**frame.data['features'],region=frame.data.get('region'),
                frame_sha256=frame.data['sha'],positive=frame.label=='smoke')


def _learn(db,p,grant,row,revision,verify=False,*,pending=None):
    candidate,note,_ = _evaluate(db,p,grant,row,revision,verify,pending=pending)
    return candidate,note


def _evaluate(db,p,grant,row,revision,verify=False,*,pending=None,active=None,support_only=False,deadline=None):
    """Validate the serving version and build the next one from a single database read."""
    from .fire_learning import train
    from .fire_review_source import capture
    s=samples.SpotFrame
    duplicate=select(s.id).where(s.workspace_id==p.workspace_id,s.scope==_scope(row),
                                s.sha==FireFrame.data['sha'].as_string()).exists()
    query=_closed(p,grant,row).where(FireFrame.label.in_(['smoke','clear']),~duplicate)
    captures=[]
    challenges=[]
    omitted=0
    query=query.add_columns(Observation).order_by(FireFrame.observed,FireFrame.id)
    if deadline is not None:
        if monotonic()>=deadline:
            return None,'',False
        query=query.execution_options(yield_per=32)
    for frame,task,observation in db.execute(query):
        if deadline is not None and monotonic()>=deadline:
            return None,'',False
        if (not isinstance(frame.data,dict) or not isinstance(frame.data.get('features'),dict)
                or type(frame.data.get('label_revision',0)) is not int):
            return None,'请先核对归档复核记录。',False
        origin=capture(db,p,row,grant,observation,frame)
        if origin is None:
            omitted+=1
            continue
        if verify:
            try:
                _image(db,p,(frame,task))
            except (HTTPException,OSError):
                if pending is not None:
                    pending['needs_evaluation']=True
                return None,'请在原图恢复后重新评估。',False
        try:
            day=partition.capture_day(frame.observed,observation.observed_at)
        except ValueError as exc:
            return None,str(exc),False
        example=_example(frame)
        # Later findings can block a rollback but never improve an old score.
        # A human decision is evidence about the incident even if the auxiliary
        # detector was down. Never predict or score on a missing feature.
        if example.get('secondary_score') is not None:
            challenges.append(example)
        captures.append((frame.data.get('label_revision',0),origin,(task.id,day,example)))
    note=f'有 {omitted} 张画面因画质受限或采集来源无法核实，已排除。' if omitted else ''
    supported=False
    try:
        pairs=partition.links(db,p.workspace_id,grant)
        supported=partition.still_supported(active,row.channel_id,captures,pairs,challenges)
        if support_only:
            return None,'',supported
        examples,proof=partition.snapshot(row.channel_id,captures,pairs,revision)
        candidate=train(examples,threshold=grant.data['threshold'])
        reason=partition.objection(candidate['model'],challenges)
        if reason:
            candidate.update(recommended=False,reason=reason)
    except ValueError as exc:
        return None,note+str(exc),supported
    candidate.update(revision=revision,partition=partition.POLICY,training_digest=proof)
    return candidate,note+candidate['reason'],supported


def _revalidated(db,p,grant,row,target):
    if not target:
        return False
    try:
        check,_=_learn(db,p,grant,row,target['revision'],verify=True)
        return bool(check and check['recommended'] and digest(check)==digest(target))
    except (HTTPException, KeyError, TypeError, ValueError, OverflowError, AttributeError):
        return False


@router.post('')
def update(app_id:str,grant_id:UUID,body:Change,p:P,db:DB):
    from .models import Audit
    grant,row,book=_access(db,p,app_id,grant_id,write=True)
    key=str(body.request_id)
    # Preserve the signatures of pending requests from older clients.
    fields=body.model_dump(mode='json')
    if body.detail_version is None:
        fields.pop('detail_version')
    elif body.action != 'detail_label':
        raise HTTPException(422,'请核对画面类型。')
    if body.consent is None:
        fields.pop('consent')
    if body.region is None:
        fields.pop('region')
    elif body.action not in ('label','spot_label','hint_label','detail_label') or body.label!='smoke':
        raise HTTPException(422,'只有确认有烟的画面可以标记烟羽。')
    sig=digest([row.id,_scope(row),fields])
    event='industry.fire.review'
    repeat=db.scalar(select(Audit).filter_by(workspace_id=p.workspace_id,action=event,object_id=key))
    if repeat:
        if repeat.actor_id==p.user_id and repeat.data['signature']==sig:
            if body.action=='hint_label' or (body.action in ('label','spot_label')
                    and repeat.data.get('previous') and not repeat.data.get('active')):
                return dict(ok=True, restored=bool(repeat.data.get('previous') and not repeat.data.get('active')))
            return {'ok':True}
        raise HTTPException(409,'复核请求已变化，请刷新后重试。')
    if (book.version if book else 0)!=body.version:
        raise HTTPException(409,'复核进度已变化，请刷新后核对。')
    if body.action=='detail_label':
        revision = details.decide(db,p,row,grant,body)
        audit(db,p,event,key,dict(signature=sig,watch=row.id,version=body.version,action=body.action,
              frame=str(body.frame_id),label=body.label,region=body.region,detail_version=revision))
        db.commit()
        return {'ok':True}
    if not book:
        book=FireBook(workspace_id=p.workspace_id,scope=_scope(row),version=0,data={})
        db.add(book)
    if body.action not in ('label','spot_label','hint_label') and (body.frame_id or body.label):
        raise HTTPException(422,'请单独提交复核结果。')
    learning=_allowed(db,book)
    proof=_review_proof(book)
    data=partition.usable(book.data) if learning else dict(proof)
    previous=data.get('active')
    version=book.version+1
    if body.action in ('hint_label','publish') and not hints.intact(db,row,grant,book):
        raise HTTPException(409,'补查记录无法核对，请先恢复原记录。')
    # An unreadable earlier image blocks release. It must not prevent a
    # human veto on a different intact image. Its own bytes are checked below.
    if body.action in ('spot_label','publish') and not samples.intact(
            db,row,book,verify=body.action=='publish'):
        raise HTTPException(409,'抽查记录无法核对，请先恢复原记录。')
    if body.action in ('start_sampling','stop_sampling'):
        samples.configure(db,p,row,body.action=='start_sampling',body.consent)
    elif body.action in ('label','spot_label','hint_label'):
        if not body.frame_id or not body.label:
            raise HTTPException(422,'请选择画面和复核结论。')
        spot=body.action=='spot_label'
        hint=body.action=='hint_label'
        if hint:
            frame,_=hints.load(db,p,row,grant,body.frame_id)
        elif spot:
            frame=samples.find(db,row,body.frame_id)
            samples.original(frame)
        else:
            pair=db.execute(_closed(p,grant,row).where(FireFrame.id==str(body.frame_id))).first()
            _image(db,p,pair)
            frame,_=pair
        if frame.label==body.label and (not body.region or body.region==frame.data.get('region')):
            raise HTTPException(409,'本次结论已保存，请刷新。')
        correction=frame.label in ('clear','smoke')
        frame.label=body.label
        frame.version+=1
        frame.data={**frame.data,'reviewer':p.user_id,'reviewed':now().isoformat(),'label_revision':version}
        if body.region:
            frame.data['region']=body.region
        else:
            frame.data.pop('region',None)
        db.flush()
        if hint:
            data['hint_basis']=hints.basis(db,row,grant)
        if spot:
            data['spot_basis']=samples.basis(db,row)
        if learning and not (spot or hint):
            data['candidate'],data['note'],supported=_evaluate(
                db,p,grant,row,version,verify=bool(data.get('needs_evaluation')),pending=data,
                active=previous)
            if data['candidate']:
                data.pop('needs_evaluation',None)
            if previous and not correction and not supported:
                detail=data['note'] if data.get('needs_evaluation') else ''
                data.update(active=None,history=[],note='复核依据已变化，已恢复原补查规则。'+detail)
        if hint and previous:
            try:
                unsafe=counts_as_error(hints.challenge(db,p,row,grant,previous))
            except HTTPException:
                unsafe=True
            if unsafe:
                data.update(active=None,history=[],note='补查结果与复核记录不符，已恢复原补查规则。')
        if spot and previous:
            try:
                bad=counts_as_error(samples.challenge(db,row,previous))
            except HTTPException:
                bad=True
            if bad:
                data.update(active=None,history=[],note='抽查未通过，已恢复原补查规则。')
        if not (spot or hint) and correction and previous:
            data['history']=[]
            data['active']=None
            data['note']='已更正复核记录，已恢复原补查规则。'+data['note']
    elif body.action=='authorize':
        if learning:
            raise HTTPException(409,'已允许在本机学习。')
        data={**proof,'authorized_by':p.user_id}
        data['candidate'],data['note']=_learn(db,p,grant,row,version,verify=True,pending=data)
    elif body.action=='reassess':
        if not learning or not data.get('needs_evaluation'):
            raise HTTPException(409,'请刷新后核对补查方案。')
        data['candidate'],data['note']=_learn(db,p,grant,row,version,verify=True,pending=data)
        if data['candidate']:
            data.pop('needs_evaluation',None)
    elif body.action=='revoke':
        data=proof
    elif body.action=='publish':
        candidate=data.get('candidate')
        if not candidate or not candidate['recommended'] or (previous and previous['revision']==candidate['revision']):
            raise HTTPException(409,'暂无可启用的补查模型。')
        if not _revalidated(db,p,grant,row,candidate):
            raise HTTPException(409,'核验依据已变化，请重新复核。')
        if counts_as_error(samples.challenge(db,row,candidate,verify=True)):
            raise HTTPException(409,'补查结果与抽查标记不符，已保留原方案。')
        if counts_as_error(hints.challenge(db,p,row,grant,candidate,verify=True)):
            raise HTTPException(409,'补查结果与复核标记不符，暂不能启用。')
        if previous:
            data['history']=[*data.get('history',[]),previous][-5:]
        data.update(active=candidate,note='已启用补查模型。')
    else:
        if not previous:
            raise HTTPException(409,'当前已使用原补查规则。')
        # Explicitly choosing the original rules cannot restore a different
        # model if damaged evidence happens to recover during confirmation.
        history=[] if body.action=='restore_default' else list(data.get('history',[]))
        target=history.pop() if history else None
        if target:
            try:
                safe=(_revalidated(db,p,grant,row,target) and hints.intact(db,row,grant,book)
                      and samples.intact(db,row,book,verify=True)
                      and not counts_as_error(samples.challenge(db,row,target,verify=True))
                      and not counts_as_error(hints.challenge(db,p,row,grant,target,verify=True)))
            except (HTTPException, KeyError, TypeError, ValueError, OverflowError, AttributeError):
                safe=False
            if not safe:
                target,history=None,[]
                # A damaged spot check can be repaired separately. Retain a
                # candidate only if its training evidence still reproduces it.
                if not _revalidated(db,p,grant,row,data.get('candidate')):
                    data.update(candidate=None,needs_evaluation=True)
        data.update(active=target,history=history,note='已退回上一版。' if target else '已恢复原补查规则。')
    if not data.get('active'):
        data.pop('active_digest',None)
    elif body.action in ('publish','rollback'):
        data['active_digest']=digest(data['active'])
    book.version=version
    book.data=data
    audit(db,p,event,key,dict(signature=sig,watch=row.id,version=version,action=body.action,
        frame=str(body.frame_id) if body.frame_id else None,label=body.label,
        **({'region':body.region} if body.region else {}),
        previous=previous and previous['revision'],active=(data.get('active') or {}).get('revision'),
        basis=(data.get('candidate') or {}).get('training_digest')))
    db.commit()
    if body.action=='hint_label' or (body.action in ('label','spot_label') and previous and not data.get('active')):
        return dict(ok=True, restored=bool(previous and not data.get('active')))
    return {'ok':True}

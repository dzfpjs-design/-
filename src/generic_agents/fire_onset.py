"""Keep an opt-in, bounded pre-alarm sequence separate from observations and training.

The timeline uses server receipt times. PTS validates order within one read only.
The two human observations bound what is visible in these photos, not ignition.
"""
from collections import deque
from datetime import datetime, timedelta
from hashlib import sha256
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Response
from pydantic import Field, field_validator, model_validator
from sqlalchemy import DateTime, ForeignKey, LargeBinary, String, func, select, update
from sqlalchemy.orm import Mapped, mapped_column

from .contracts import Contract, digest
from .fire_notice import authenticated, marker
from .fire_review import FireFrame, _access, _closed, _scope
from .industry_automation import IndustryAlarm
from .models import Audit, Base, Observation, Payload, Row, Scoped, now
from .services import audit, scoped
from .setup_api import DB, P

router = APIRouter(prefix='/api/industry-apps/{app_id}/video-watch/{grant_id}/review/{frame_id}/onset')
LIMIT = 8
BYTE_LIMIT = 4*1024*1024
WATCH_LIMIT = 64*1024*1024
KEEP_DAYS = 7
EVENT = 'industry.fire.onset.mark'
PROOF = 'industry.fire.onset.saved'


class FireWindow(Row, Scoped, Payload, Base):
    __tablename__ = 'industry_fire_alarm_windows'
    scope: Mapped[str] = mapped_column(String(64),index=True)
    watch_id: Mapped[str] = mapped_column(ForeignKey('industry_video_watches.id'),index=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True),index=True)
    signal: Mapped[str] = mapped_column(ForeignKey('observations.id'),unique=True)
    images: Mapped[bytes | None] = mapped_column(LargeBinary,deferred=True)


def expire(db,workspace,*,stop=None):
    """Erase temporary JPEGs only. Retain all human decisions and provenance."""
    query=select(FireWindow.id).filter_by(workspace_id=workspace)
    if stop is not None:
        query=query.where(FireWindow.watch_id==stop,FireWindow.expires_at.is_not(None))
    else:
        query=query.where(FireWindow.expires_at<=now()).order_by(FireWindow.expires_at).limit(32)
        query=query.with_for_update(skip_locked=True)
    ids=list(db.scalars(query))
    if ids:
        db.execute(update(FireWindow).where(FireWindow.workspace_id==workspace,
                   FireWindow.id.in_(ids)).values(images=None,expires_at=None))


class ContextMark(Contract):
    kind: Literal['cloud', 'landmark', 'plume']
    region: list[float]

    @field_validator('region', mode='before')
    @classmethod
    def check_region(cls, value):
        from .fire_learning import _box
        if not _box(value):
            raise ValueError('请标出附加位置。')
        return value


def _overlap(a, b):
    """Reject a second interpretation of the same place, including IoU exactly 0.5."""
    width = max(0., min(a[2], b[2]) - max(a[0], b[0]))
    height = max(0., min(a[3], b[3]) - max(a[1], b[1]))
    total = (a[2]-a[0])*(a[3]-a[1]) + (b[2]-b[0])*(b[3]-b[1])
    return 3 * width * height >= total * (1 - 1e-12)


class Mark(Contract):
    version: int = Field(strict=True,ge=1)
    request_id: UUID
    index: int = Field(strict=True,ge=0,lt=LIMIT)
    label: Literal['clear','smoke','other','uncertain'] | None = None
    region: list[float] | None = None
    context: list[ContextMark] | None = Field(default=None, max_length=4)

    @field_validator('region', mode='before')
    @classmethod
    def check_region(cls, value):
        from .fire_learning import _box
        _box(value)
        return value

    @model_validator(mode='after')
    def check_label(self):
        if 'context' in self.model_fields_set:
            if self.context is None or self.model_fields_set & {'label', 'region'}:
                raise ValueError('请分开提交见烟判读和附加位置。')
            return self
        if 'label' not in self.model_fields_set:
            raise ValueError('请选择判读结果。')
        if self.region is not None and self.label not in ('smoke','other'):
            raise ValueError('仅见烟画面可标记烟羽位置。')
        if self.label == 'other' and self.region is None:
            raise ValueError('请标出另一处烟羽。')
        return self


def _seconds(a,b):
    return (a[0]-b[0]).total_seconds()


def _connected(new,prior):
    elapsed = _seconds(new,prior)
    media = (new[1]-prior[1])/1_000_000
    return (0<elapsed<=2 and 0<media<=2 and new[2]>prior[2] and
            abs(elapsed-media)<=.5 and new[3]!=prior[3])


def _sample(stamp,raw,result):
    clock = result.get('media_clock') or {}
    pts,num = clock.get('pts_us'),clock.get('ordinal')
    if (type(pts) is not int or type(num) is not int or num<0 or stamp.tzinfo is None
            or result.get('view_stable') is not True or result.get('signal_missing') or result.get('view_changed')
            or result.get('visibility') in ('limited','unknown')
            or result.get('observation_issue') in ('frozen','stale','low_detail')
            or not raw or len(raw)>BYTE_LIMIT):
        return None
    return stamp,pts,num,sha256(raw).hexdigest(),raw


class BeforeAlarm:
    """A worker-local rolling buffer scoped to exactly one authorized video segment."""
    def __init__(self):
        self.history = deque()
        self.size = 0

    def clear(self):
        self.history.clear()
        self.size = 0

    def steps(self,batch,results,index):
        if any(r.get('comparison_failed') for r in results):
            self.clear()
            return None
        selected = None
        for i,((stamp,raw),result) in enumerate(zip(batch,results,strict=True)):
            item = _sample(stamp,raw,result)
            if not item or (self.history and not _connected(item,self.history[-1])):
                self.clear()
            if not item:
                continue
            if result['alarm'] and i>=index:
                if i==index and self.history:
                    selected = self.choose(item)
                # Earlier frames of the same burst may already contain smoke.
                # Never carry an emitted alarm into a subsequent incident.
                self.clear()
                continue
            self.history.append(item)
            self.size += len(raw)
            while _seconds(item,self.history[0])>60:
                self.size -= len(self.history.popleft()[4])
            while len(self.history)>120 or self.size>BYTE_LIMIT*3:
                # Keep the oldest reference and the actual latest sample for
                # the next continuity check. Thin densely sampled stretches
                # first, with extra precision close to the alarm. No resampling
                # across a clock break or an unusable view.
                rows = list(self.history)
                drop = min(range(1,len(rows)-1), key=lambda j:
                           _seconds(rows[j+1],rows[j-1]) / (2+min(20,_seconds(item,rows[j]))))
                self.size -= len(rows[drop][4])
                del self.history[drop]
        return selected

    def choose(self,anchor):
        rows = [r for r in self.history if 0<_seconds(anchor,r)<=60
                and abs((anchor[1]-r[1])/1_000_000-_seconds(anchor,r))<=1]
        used = {anchor[3]}
        chosen = []
        size = 0
        # The byte cap may be reached before all eight targets fit. Save a
        # near and a distant reference before filling the intermediate times.
        for seconds in (.5,55,3,12,1.5,6,22,36):
            options = [r for r in rows if r[3] not in used and size+len(r[4])<=BYTE_LIMIT]
            if not options:
                break
            row = min(options,key=lambda r:abs(_seconds(anchor,r)-seconds))
            used.add(row[3])
            chosen.append(row)
            size += len(row[4])
        if chosen:
            return anchor,sorted(chosen,key=lambda r:r[0])


def _meta(item):
    at,pts,num,sha,raw = item
    return dict(at=at.isoformat(),pts=pts,ordinal=num,sha=sha,size=len(raw))


def retain(db,p,row,grant,signal,selection):
    from .evidence import inspect_content
    if not (row.data.get('continuous') and row.data.get('retain_before') and selection and signal):
        return
    anchor,items = selection
    dimensions = inspect_content(anchor[4],'image/jpeg')
    if not all(inspect_content(item[4],'image/jpeg')==dimensions for item in items):
        raise ValueError('Camera format changed')
    info = dict(marker=marker(row,grant),receipt=row.data['receipt'],signal=signal,
                alarm=_meta(anchor),frames=[_meta(r) for r in items])
    if row.data.get('duty_before') is True:
        info['duty_before'] = True
    scope = _scope(row)
    # The caller holds the watch lock. Never evict another review to make space.
    size = db.scalar(select(func.sum(func.octet_length(FireWindow.images))).filter_by(
        workspace_id=row.workspace_id,watch_id=row.id).where(FireWindow.expires_at.is_not(None))) or 0
    images=b''.join(r[4] for r in items)
    if size+len(images)>WATCH_LIMIT:
        return 'full'
    entry = FireWindow(workspace_id=row.workspace_id,signal=signal,scope=scope,watch_id=row.id,
                       expires_at=now()+timedelta(days=KEEP_DAYS),images=images,data=dict(info=info,marks={}))
    db.add(entry)
    audit(db,p,PROOF,signal,dict(proof=digest([scope,info])))
    db.flush()


def availability(db,row,grant,frames,*,history=False):
    if not row.data.get('retain_before'):
        return set()
    keys = [f.signal for f,t in frames if f.label in (None,'smoke') and not f.task_id]
    if not keys:
        return set()
    active = FireWindow.expires_at>now()
    selection = active if not history else (
        (FireWindow.expires_at.is_(None) | ~active) & (FireWindow.version>1))
    return set(db.scalars(select(FireWindow.signal).where(
        FireWindow.workspace_id==row.workspace_id,FireWindow.scope==_scope(row),
        FireWindow.watch_id==row.id,selection,
        FireWindow.data['info']['marker'].as_string()==marker(row,grant),
        FireWindow.signal.in_(keys))))


def _check(ok):
    if not ok:
        raise HTTPException(409,'无法核对这组报警画面，请刷新后重试。')


def _verify_images(window):
    images = window.images
    info = window.data['info']
    _check(0<len(info['frames'])<=LIMIT and len(images)<=BYTE_LIMIT)
    offset = 0
    parts = []
    seen = {info['alarm']['sha']}
    prev = None
    at = datetime.fromisoformat(info['alarm']['at'])
    for entry in info['frames']:
        raw = images[offset:offset+entry['size']]
        t = datetime.fromisoformat(entry['at'])
        _check(raw and entry['sha'] not in seen and sha256(raw).hexdigest()==entry['sha']
               and (prev is None or prev<t) and 0<(at-t).total_seconds()<=60)
        seen.add(entry['sha'])
        prev = t
        parts.append(raw)
        offset += entry['size']
    _check(offset==len(images))
    return parts


def _review_proof(entry):
    fields = [entry.id,entry.signal,entry.version,entry.data['marks'],entry.data['locations']]
    if 'contexts' in entry.data:
        fields.append(entry.data['contexts'])
    return digest(fields)


def _check_review(db,entry,frame):
    # Find the latest recorded revision independently of the mutable snapshot.
    # Old label-only windows have no position receipt.
    receipts = select(Audit).filter_by(workspace_id=entry.workspace_id,action=EVENT).where(
        Audit.data['frame'].as_string()==frame.id,Audit.data['review_proof'].as_string().is_not(None))
    proof = db.scalar(receipts.order_by(Audit.data['version'].as_integer().desc(),
                                        Audit.created_at.desc()).limit(1))
    if proof is None:
        _check(not {'contexts', 'locations', 'review_receipt'}.intersection(entry.data))
    else:
        _check(proof.data['review_proof']==_review_proof(entry)
               and proof.data['version']==entry.version and proof.object_id==entry.data['review_receipt'])


def _window_binding(db,watch,grant,entry,frame,obs):
    """Match the saved sequence to the audited capture and original photo."""
    from .industry_incidents import _frame_audit, _uncertain_view
    from .industry_camera_reports import _ACTION
    from types import SimpleNamespace

    actor = SimpleNamespace(workspace_id=entry.workspace_id,user_id=watch.actor_id)
    proof = _frame_audit(db,actor,frame.signal,PROOF)
    info = entry.data['info']
    _check(proof['proof']==digest([entry.scope,info]) and info['signal']==frame.signal
           and info['marker']==marker(watch,grant))
    log = _frame_audit(db,actor,frame.signal,'industry.video.frame')
    photo = _frame_audit(db,actor,frame.signal,_ACTION)
    stamp = info['alarm']
    _check(not log.get('signal_missing') and not _uncertain_view(log)
           and log['alarm_watch']==info['marker'] and log['receipt']==info['receipt']
           and log['media_clock']==dict(pts_us=stamp['pts'],ordinal=stamp['ordinal'])
           and frame.observed==obs.observed_at==datetime.fromisoformat(stamp['at'])
           and frame.data['photo']==photo['image'] and frame.data['sha']==photo['sha']==stamp['sha'])
    return info, log, photo


def _load(db,p,app_id,grant_id,frame_id,write=False,*,history=False):
    from .industry_observation import _reading

    grant,watch,_ = _access(db,p,app_id,grant_id,write=write)
    pair = db.execute(_closed(p,grant,watch).where(FireFrame.id==str(frame_id))).first()
    if (not pair or not watch.data.get('continuous') or not watch.data.get('retain_before')
            or pair[0].label!='smoke' or pair[0].task_id):
        raise HTTPException(404,'未找到可核对的报警记录。')
    frame,task = pair
    query = select(FireWindow).filter_by(workspace_id=p.workspace_id,watch_id=watch.id,
                       scope=frame.scope,signal=frame.signal)
    if history and not write:
        query = query.where(FireWindow.version>1,
                            FireWindow.expires_at.is_(None) | (FireWindow.expires_at<=now()))
    else:
        query = query.where(FireWindow.expires_at>now())
    entry = db.scalar(query.with_for_update() if write else query)
    if not entry:
        raise HTTPException(404,'没有可核对的报警前画面。')
    alarm = db.scalar(select(IndustryAlarm).filter_by(workspace_id=p.workspace_id,signal_id=frame.signal,
                        release_id=grant.release_id,task_id=task.id))
    _check(alarm is not None)
    obs = scoped(db,Observation,frame.signal,p)
    try:
        _window_binding(db,watch,grant,entry,frame,obs)
        reading = _reading(db,p,grant,obs)
        _check(reading and authenticated(db,p,dict(id=app_id,release_id=grant.release_id),grant,obs,reading))
        _check_review(db,entry,frame)
        parts = [] if history else _verify_images(entry)
    except (KeyError,TypeError,ValueError,AttributeError,OverflowError,OSError) as exc:
        raise HTTPException(409,'画面或来源记录不完整，请核对后重试。') from exc
    if not history and (not entry.expires_at or entry.expires_at <= now()):
        raise HTTPException(404,'没有可核对的报警前画面。')
    return entry,frame,alarm,parts


def _conflicts(detail, target, items):
    # An old box awaiting a new target does not veto a fresh, independent review.
    return bool(detail and detail['region'] and detail['target'] == target and
                any(_overlap(detail['region'], item['region']) for item in items))


def _summary(db,entry,frame,alarm,app_id):
    from .industry_alert_display import first_displays
    opened = db.scalar(select(Audit.id).filter_by(workspace_id=entry.workspace_id,
        object_id=alarm.task_id,action='industry.alert.created').where(
            Audit.data['signal_id'].as_string()==frame.signal))
    views = (first_displays(db,entry.workspace_id,app_id,[alarm.task_id]).get(alarm.task_id,{})
             if opened else {})
    first_view = min(views,key=views.get,default=None)
    marks = entry.data['marks']
    target = frame.data.get('region')
    locations = entry.data.get('locations',{})
    rows = []
    for i, item in enumerate(entry.data['info']['frames']):
        key = str(i)
        label = marks.get(key)
        row = dict(index=i,at=item['at'],label=label)
        detail = locations.get(key)
        if label in ('smoke','other') and (detail or {}).get('target') != target:
            # Keep the earlier annotation, but never silently apply it to a moved target.
            row.update(label=None,previous_label=label,needs_review=True)
        if detail and detail['region']:
            row['region'] = detail['region']
        context = entry.data.get('contexts', {}).get(key)
        if context:
            row['context'] = context['items']
            conflict = _conflicts(detail, target, context['items'])
            if conflict or context['target'] != target or context['anchor_version'] != frame.version:
                row['context_needs_review'] = True
            if conflict:
                row['context_conflict'] = True
        rows.append(row)
    first = next((r['index'] for r in rows if r['label']=='smoke'),len(rows))
    last = next((r['at'] for r in reversed(rows[:first]) if r['label']=='clear'),None)
    return dict(version=entry.version+frame.version,frames=rows,clear_at=last,alarm_region=target,
                smoke_at=rows[first]['at'] if first<len(rows) else frame.observed,alarm_at=frame.observed,
                posted_at=alarm.created_at,opening=bool(opened),shown_at=views.get(first_view),
                display_role=first_view, assigned_shown_at=views.get('assigned'), admin_shown_at=views.get('admin'))


@router.get('')
def overview(app_id:str,grant_id:UUID,frame_id:UUID,p:P,db:DB,response:Response):
    response.headers['Cache-Control']='private, no-store'
    entry,frame,alarm,_ = _load(db,p,app_id,grant_id,frame_id)
    return _summary(db,entry,frame,alarm,app_id)


@router.get('/history')
def history(app_id:str,grant_id:UUID,frame_id:UUID,p:P,db:DB,response:Response):
    response.headers['Cache-Control']='private, no-store'
    entry,frame,alarm,_ = _load(db,p,app_id,grant_id,frame_id,history=True)
    return dict(_summary(db,entry,frame,alarm,app_id),archived=True)


@router.get('/{index}')
def original(app_id:str,grant_id:UUID,frame_id:UUID,index:int,p:P,db:DB):
    _,_,_,parts = _load(db,p,app_id,grant_id,frame_id)
    if not 0<=index<len(parts):
        raise HTTPException(404,'未找到这张画面。')
    return Response(parts[index],media_type='image/jpeg',headers={'Cache-Control':'private, no-store',
                    'X-Content-Type-Options':'nosniff'})


@router.post('')
def mark(app_id:str,grant_id:UUID,frame_id:UUID,body:Mark,p:P,db:DB,response:Response):
    response.headers['Cache-Control']='private, no-store'
    entry,frame,alarm,parts = _load(db,p,app_id,grant_id,frame_id,write=True)
    if body.index>=len(parts):
        raise HTTPException(422,'请选择报警前的画面。')
    key = str(body.request_id)
    fields = body.model_dump(mode='json', exclude_unset=True)
    if body.region is None:
        fields.pop('region', None)
    signature = digest([entry.id,frame.id,p.user_id,fields])
    repeated = db.scalar(select(Audit).filter_by(workspace_id=p.workspace_id,action=EVENT,object_id=key))
    if repeated:
        if repeated.actor_id!=p.user_id or repeated.data.get('signature')!=signature:
            raise HTTPException(409,'提交已变化，请刷新记录。')
        return _summary(db,entry,frame,alarm,app_id)
    if body.version!=frame.version+entry.version:
        raise HTTPException(409,'已有新的复核记录，请刷新。')
    marks = dict(entry.data['marks'])
    locations = dict(entry.data.get('locations',{}))
    position = str(body.index)
    before = marks.get(position)
    previous_location = locations.get(position)
    extra, log = {}, {}
    if body.context is not None:
        # These are independent archive decisions. Do not read duty impressions,
        # modify the primary label, or classify a whole frame as a training negative.
        items = fields['context']
        if any(_overlap(item['region'], prior['region'])
               for i, item in enumerate(items) for prior in items[:i]):
            raise HTTPException(422,'附加位置之间有重叠，请调整范围。')
        target = frame.data.get('region')
        if _conflicts(previous_location, target, items):
            raise HTTPException(422,'附加位置与当前判读位置重叠，请调整范围。')
        contexts = dict(entry.data.get('contexts', {}))
        previous = contexts.pop(position, None)
        if items:
            contexts[position] = dict(items=items, target=target, anchor_version=frame.version)
        changed = previous != contexts.get(position)
        extra = dict(contexts=contexts)
        log = dict(previous_context=previous, context=contexts.get(position))
    else:
        marks.pop(position, None)
        locations.pop(position, None)
        if body.label is not None:
            marks[position] = body.label
        if body.label in ('smoke','other'):
            locations[position] = dict(region=body.region,target=frame.data.get('region'))
        changed = before!=body.label or previous_location!=locations.get(position)
    if changed:
        entry.data = {**entry.data,'marks':marks,'locations':locations,'review_receipt':key,**extra}
        entry.version += 1
    audit(db,p,EVENT,key,dict(signature=signature,frame=frame.id,task=alarm.task_id,
        position=body.index,sha=entry.data['info']['frames'][body.index]['sha'],
        previous=before,label=marks.get(position),version=entry.version,anchor_version=frame.version,
        previous_location=previous_location,location=locations.get(position),
        review_proof=_review_proof(entry) if changed else None, **log))
    db.flush()
    result = _summary(db,entry,frame,alarm,app_id)
    if entry.expires_at <= now():
        raise HTTPException(404,'没有可核对的报警前画面。')
    db.commit()
    return result

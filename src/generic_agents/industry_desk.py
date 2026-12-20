"""Task-scoped situation view and private, evidence-grounded operator conversations."""
import base64
import math
import secrets
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import Field
from sqlalchemy import ForeignKey, Index, String, UniqueConstraint, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .contracts import Contract, digest
from .industry_permits import IndustryPermitRecord
from .industry_preview import load_app, load_task_app
from .industry_tasks import DB, P, _one, _view, _business, _current, tasks
from .models import Base, Capability, Row, Scoped
from .services import audit

router = APIRouter(prefix='/api/industry-apps/{app_id}')


class IndustryDeskRecord(Row, Scoped, Base):
    __tablename__ = 'industry_desk_records'
    __table_args__ = (UniqueConstraint('workspace_id','app_id','actor_id','nonce'),
                      Index('ix_industry_desk_task','workspace_id','task_id','kind','created_at'))
    app_id: Mapped[str] = mapped_column(ForeignKey('domain_instances.id'))
    task_id: Mapped[str] = mapped_column(ForeignKey('industry_tasks.id'))
    actor_id: Mapped[str] = mapped_column(ForeignKey('users.id'))
    kind: Mapped[str] = mapped_column(String(20))
    nonce: Mapped[str] = mapped_column(String(64))
    data: Mapped[dict] = mapped_column(JSONB)


R = IndustryDeskRecord


def _base(db, p, app_id, task_id, write=False):
    frozen = load_task_app(db, p, app_id, task_id, for_write=write, task_only=True)
    if frozen.get('execution') != 'agents':
        raise HTTPException(404, '当前应用未启用智能办理。')
    row = _one(db, frozen, p, task_id, lock=write)
    if write and row.urgent:
        from .fire_joint_dispatch import guard
        guard(db, row)
    return frozen, row


def _records(p, task, kind):
    return select(R).filter_by(workspace_id=p.workspace_id, app_id=task.app_id, task_id=task.id,
                               kind=kind).order_by(R.created_at.desc(), R.id.desc())


def _prior(db, p, task, nonce, kind):
    item = db.scalar(select(R).filter_by(workspace_id=p.workspace_id, app_id=task.app_id,
                                        nonce=nonce, actor_id=p.user_id))
    if item and (item.kind != kind or item.task_id != task.id):
        raise HTTPException(409, '请求已用于另一项操作。')
    return item


def _record(db, p, task, nonce, kind, data):
    item = R(workspace_id=p.workspace_id, app_id=task.app_id, task_id=task.id, actor_id=p.user_id,
             kind=kind, nonce=nonce, data=data)
    db.add(item)
    db.flush()
    return item


class Version(Contract):
    version: int = Field(strict=True, ge=1)


def _assigned(p, app, task):
    return task.status == 'in_progress' and task.accepted_by == p.user_id == _current(app, task)[2]['user_id']


@router.post('/tasks/{task_id}/draft-access')
def draft_access(app_id: str, task_id: str, body: Version, db: DB, p: P, response: Response):
    """Only the current signer may recover the encrypted device-local copy."""
    response.headers['Cache-Control'] = 'private, no-store'
    app, task = _base(db, p, app_id, task_id, True)
    if not _assigned(p, app, task) or task.version != body.version:
        raise HTTPException(409, '签收或任务进度已变化。')
    nonce = digest([task.id, task.current_step_id, task.version, task.accepted_at.timestamp(), p.user_id])
    entry = _prior(db, p, task, nonce, 'draft')
    if not entry:
        entry = _record(db, p, task, nonce, 'draft', {'key':base64.b64encode(secrets.token_bytes(32)).decode()})
    result = {'key':entry.data['key'], 'version':task.version}
    db.commit()
    return result


class Pin(Version):
    request_id: UUID
    revision: int = Field(strict=True, ge=0)
    longitude: float = Field(strict=True, ge=-180, le=180, allow_inf_nan=False)
    latitude: float = Field(strict=True, ge=-90, le=90, allow_inf_nan=False)
    reason: str = Field(min_length=1, max_length=180, pattern=r'^[^\x00]+$')


def _pin(point):
    return {**point.data['value'], 'at':point.created_at} if point else None


@router.post('/tasks/{task_id}/place')
def locate(app_id: str, task_id: str, body: Pin, p: P, db: DB, response: Response):
    response.headers['Cache-Control'] = 'no-store'
    app, task = _base(db, p, app_id, task_id, True)
    if task.status == 'completed' or not (p.role == 'admin' or _assigned(p, app, task)):
        raise HTTPException(403, '请由签收人或管理员核对在办任务位置。')
    nonce, signature = str(body.request_id), digest(body.model_dump(mode='json'))
    previous = _prior(db, p, task, nonce, 'place')
    current = db.scalar(_records(p, task, 'place').limit(1))
    if previous:
        if previous.data['hash'] != signature:
            raise HTTPException(409, '请求内容已变更。')
        return _pin(current)
    if task.version != body.version or body.revision != (current.data['value']['revision'] if current else 0):
        raise HTTPException(409, '任务或位置已变更，请刷新核对。')
    if not body.reason.strip():
        raise HTTPException(422, '请填写位置依据。')
    pos = dict(lon=body.longitude, lat=body.latitude, reason=body.reason.strip(), revision=body.revision+1)
    item = _record(db, p, task, nonce, 'place', {'value':pos,'hash':signature})
    audit(db, p, 'industry.location.confirmed', task.id, {'record': item.id, 'revision':pos['revision']})
    result = _pin(item)
    db.commit()
    return result


def _map_task(p, view, point, shape):
    boundary = shape.data.get('boundary') if shape and shape.action != 'withdraw' else None
    result = {k:view[k] for k in ('id','version','title','subject','business_name','current_step_name',
                                   'created_at','urgent','status','can_handle','accepted_at')}
    result['point'] = _pin(point)
    result['boundary'] = boundary or []
    result['area'] = ('变化图斑' if shape.action == 'compare' else '批准范围') if boundary else None
    result['can_locate'] = (view['status'] != 'completed' and
                            (p.role == 'admin' or bool(view['can_handle'] and view['accepted_at'])))
    if op := view.get('automation'):
        result['automation'] = op['state']
    if alert := view.get('alert'):
        result['escalated'] = alert.get('escalated', False)
    return result


def _geometry(connection, preview):
    c, s = connection.data, preview.data
    if c.get('catalog_sha256') != s['catalog_sha256']:
        raise ValueError('图层目录已更新')
    cat, sel = c['catalog'], s['selection']
    if c['protocol'] == 'wmts':
        layer = next(v for v in cat['layers'] if v['id'] == sel['layer'])
        grid = next(v for v in layer['matrix_sets'] if v['id'] == sel['matrix_set'])
        tile = next(v for v in grid['matrices'] if v['id'] == sel['matrix'])
        g = tile['geometry']
        dx, dy = g['resolution'] * tile['tile_width'], g['resolution'] * tile['tile_height']
        bounds = [g['origin_x']+sel['col']*dx, g['origin_y']-(sel.get('max_row',sel['row'])+1)*dy,
                  g['origin_x']+(sel.get('max_col',sel['col'])+1)*dx, g['origin_y']-sel['row']*dy]
        crs = g['crs']
    else:
        bounds, crs = list(map(float,sel['bbox'])), cat['crs']
    if (crs not in ('EPSG:3857','EPSG:4326','CRS:84') or len(bounds) != 4
            or not all(map(math.isfinite,bounds)) or bounds[0] >= bounds[2] or bounds[1] >= bounds[3]):
        raise ValueError('坐标系无法匹配')
    return dict(crs=crs, bounds=bounds)


def _maps(db, p):
    # Saved map previews are configuration assets. Never turn a preview into
    # a public tile URL or bypass raw-map authority.
    from .map_saved_source import current_source
    if p.role != 'admin':
        return []
    result = []
    for identity in db.scalars(select(Capability.id).filter_by(workspace_id=p.workspace_id,
            kind='source', status='published', namespace='saved_gateway_map').order_by(Capability.created_at.desc())):
        try:
            cap, preview, con = current_source(db, p, identity)
            result.append(dict(id=cap.id, name=con.data['name'], at=preview.created_at, **_geometry(con, preview)))
        except (HTTPException, ValueError, KeyError, TypeError, StopIteration):
            continue
    return result


@router.get('/situation/maps/{identity}')
def image(app_id: str, identity: UUID, p: P, db: DB):
    from .map_saved_source import current_source
    if p.role != 'admin':
        raise HTTPException(403, '需要底图读取权限。')
    load_app(db, p, app_id)
    cap, preview, con = current_source(db, p, str(identity))
    if cap.namespace != 'saved_gateway_map':
        raise HTTPException(404)
    return Response(content=base64.b64decode(preview.data['png'], validate=True), media_type='image/png',
                    headers={'Cache-Control':'private, no-store', 'X-Content-Type-Options':'nosniff'})


@router.get('/situation')
def situation(app_id: str, db: DB, p: P, response: Response, focus: UUID | None = None,
              offset: int = Query(0, ge=0, le=2147483647)):
    response.headers['Cache-Control'] = 'private, no-store'
    if load_app(db,p,app_id).get('execution') != 'agents':
        raise HTTPException(404, '当前应用未启用智能办理。')
    # The directory applies business and release permissions before pagination.
    page = tasks(app_id, p, db, response, business_key=None, bucket='open', offset=offset, limit=50)
    views = page['items']
    if focus and not any(item['id']==str(focus) for item in views):
        pinned, row = _base(db, p, app_id, str(focus))
        views.insert(0, _view(db,pinned,p,row))
    ids = [v['id'] for v in views]

    def latest(model, order, **filters):
        query = select(model).filter_by(workspace_id=p.workspace_id, app_id=app_id, **filters)
        query = query.where(model.task_id.in_(ids)).distinct(model.task_id)
        return {r.task_id:r for r in db.scalars(query.order_by(model.task_id, order.desc(), model.id.desc()))}

    points = latest(R, R.created_at, kind='place')
    shapes = latest(IndustryPermitRecord, IndustryPermitRecord.revision)
    items = [_map_task(p, v, points.get(v['id']), shapes.get(v['id'])) for v in views]
    return dict(items=items, has_more=page['has_more'], maps=_maps(db,p))


class Ask(Version):
    request_id: UUID
    thread: UUID
    question: str = Field(min_length=1, max_length=500, pattern=r'^[^\x00]+$')


def _answer(db, p, app, task, text):
    view = _view(db, app, p, task)
    steps = _business(app,task.business_key)['steps']
    completed = task.status == 'completed'
    step = None if completed else _current(app,task)[1]
    status = '已归档' if completed else '已签收' if task.accepted_by else '待签收'
    last = task.history[-1] if task.history else {}
    state = f"{view['current_step_name']} · {status}"
    facts = []
    if step:
        op = view.get('automation')
        if op:
            state = step['name'] + ' · ' + {'needs_input':'待补资料','failed':'自动办理失败',
                  'paused':'自动办理已暂停','queued':'等待自动办理'}.get(op['state'],'办理中')
        facts.append('负责岗位为'+(step.get('support_role') or step['role'])+'。')
        if op and (op.get('message') or op.get('missing')):
            facts.append((op.get('message') or '待补充')+' '+ '、'.join(op.get('missing') or []))
        if step.get('purpose'):
            facts.append(step['purpose'])
        if step.get('photo_required'):
            facts.append('本步需上传现场照片。')
        if step.get('independent_review'):
            facts.append('本步需由另一人审核。')
    else:
        facts.append(last.get('note','')[:480])
    alert = view.get('alert')
    if alert and alert['escalated']:
        facts.append('等待签收超时，已升级至工作区管理员。')
    if any(word in text for word in ('位置','地点','哪里','在哪','地块')):
        point = _pin(db.scalar(_records(p,task,'place').limit(1)))
        facts = [task.subject]
        if point:
            facts.append(f"经度 {point['lon']}，纬度 {point['lat']}。依据为{point['reason']}。")
        else:
            facts.append('未核定点位，可在态势地图中核对。')
    elif any(word in text for word in ('依据','证据','资料','历史','记录','观测','为什么','退回','照片','结果')):
        facts = []
        for item in reversed(task.history):
            if '退回' in text and not item.get('returned_to'):
                continue
            name = next((s['name'] for s in steps if s['id']==item['step_id']), '办理记录')
            count = len(item.get('attachment_ids', []))
            facts.append(name+('（退回）' if item.get('returned_to') else '')+' · '+item['note'][:220]+
                         (f'（照片 {count} 张）' if count else ''))
            if len(facts)==4:
                break
        if not facts:
            facts.append('暂未收到对应的签署记录。')
    elif any(word in text for word in ('何时','时间','多久','超时','进度','升级')):
        facts.insert(0,'发起时间 '+view['created_at'])
        if alert:
            for key,label in (('received_at','接警'),('dispatched_at','派发'),('field_at','现场反馈')):
                facts.append(label+' · '+(alert.get(key) or '尚无记录'))
    elif not any(word in text for word in ('下一','处理','做什么','谁','签收','当前','情况','状态','重点','负责','建议','缺什么')):
        facts = ['我能核对这件事的办理进度、岗位、位置和已签署的依据。请换个问法。']
    return dict(state=state, lines=facts, version=task.version)


def _messages(db, p, task):
    entries = db.scalars(_records(p,task,'message').filter_by(actor_id=p.user_id).limit(100))
    return [dict(thread=e.data['thread'], question=e.data['question'], answer=e.data['answer'],
                 at=e.created_at, id=e.id) for e in entries]


@router.get('/tasks/{task_id}/conversation')
def conversation(app_id: str, task_id: str, db: DB, p: P, response: Response):
    response.headers['Cache-Control'] = 'private, no-store'
    _, task = _base(db,p,app_id,task_id)
    return _messages(db,p,task)


@router.post('/tasks/{task_id}/conversation')
def ask(app_id: str, task_id: str, body: Ask, db: DB, p: P, response: Response):
    response.headers['Cache-Control'] = 'private, no-store'
    app, task = _base(db, p, app_id, task_id, True)
    nonce = str(body.request_id)
    old = _prior(db,p,task,nonce,'message')
    signature = digest(body.model_dump(mode='json'))
    if old:
        if old.data['hash'] != signature:
            raise HTTPException(409,'问题已变化，请重新发送。')
    else:
        if not body.question.strip():
            raise HTTPException(422, '请填写问题。')
        if body.version != task.version:
            raise HTTPException(409,'任务已更新，请刷新后再询问。')
        answer = _answer(db,p,app,task,body.question)
        _record(db,p,task,nonce,'message',dict(thread=str(body.thread),question=body.question.strip(),
                                             answer=answer,hash=signature))
    result = _messages(db,p,task)
    db.commit()
    return result

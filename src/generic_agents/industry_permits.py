"""Signed harvest plans as evidence in a patrol, never automatic clearance."""
from datetime import date
from fractions import Fraction
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Response
from pydantic import Field, StringConstraints
from sqlalchemy import ForeignKey, String, UniqueConstraint, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .contracts import Contract, digest
from .industry_preview import load_app, load_task_app
from .industry_sheets import submitted
from .industry_task_models import IndustryObjectRecord, IndustryTask
from .industry_tasks import DB, P, _business, _current, _one, _responsible
from .models import Base, Row, Scoped
from .services import audit

router = APIRouter(prefix='/api/industry-apps')


class IndustryPermitRecord(Row, Scoped, Base):
    """An append-only amendment, withdrawal or comparison against an exact revision."""
    __tablename__ = 'industry_permit_records'
    __table_args__ = (UniqueConstraint('workspace_id', 'app_id', 'request_id'),
                      UniqueConstraint('task_id', 'revision'))
    app_id: Mapped[str] = mapped_column(ForeignKey('domain_instances.id'), index=True)
    task_id: Mapped[str] = mapped_column(ForeignKey('industry_tasks.id'))
    actor_id: Mapped[str] = mapped_column(ForeignKey('users.id'))
    request_id: Mapped[str] = mapped_column(String(36))
    request_hash: Mapped[str] = mapped_column(String(64))
    revision: Mapped[int]
    action: Mapped[str] = mapped_column(String(16))
    data: Mapped[dict] = mapped_column(JSONB)


Coordinate = Annotated[str, StringConstraints(pattern=r'^-?[0-9]{1,3}(\.[0-9]{1,7})?$')]
Boundary = Annotated[list[tuple[Coordinate, Coordinate]], Field(max_length=101)]
Day = Annotated[str, StringConstraints(pattern=r'^[0-9]{4}-[0-9]{2}-[0-9]{2}$')]
Reason = Annotated[str, StringConstraints(max_length=300, pattern=r'^[^\x00]*$')]


class Submission(Contract):
    request_id: UUID
    version: int = Field(strict=True, ge=1)
    revision: int = Field(strict=True, ge=0)


class Register(Submission):
    action: Literal['register']
    number: str = Field(min_length=1, max_length=100, pattern=r'^[^\x00-\x1f]+$')
    start: Day
    end: Day
    boundary: Boundary
    verified: bool = Field(strict=True)
    reason: Reason = ''


class Withdraw(Submission):
    action: Literal['withdraw']
    reason: Reason


class Compare(Submission):
    action: Literal['compare']
    permit_id: UUID | None
    observed: Day | None
    boundary: Boundary


def _require(ok, message, status=422):
    if not ok:
        raise HTTPException(status, message)


def _day(value):
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise HTTPException(422, '请检查日期。') from None


# Exact integer predicates for local, single-ring WGS84 polygons. The decimal
# places are validated before scaling. Do not round input onto the boundary.
_SCALE = 10**7


def _cross(a, b, c):
    return (b[0]-a[0])*(c[1]-a[1]) - (c[0]-a[0])*(b[1]-a[1])


def _between(a, b, p):
    return (min(a[0], b[0]) <= p[0] <= max(a[0], b[0]) and
            min(a[1], b[1]) <= p[1] <= max(a[1], b[1]))


def _edges(ring):
    return zip(ring, ring[1:]+ring[:1])


def _crosses(a, b, c, d):
    return _cross(a, b, c)*_cross(a, b, d) < 0 and _cross(c, d, a)*_cross(c, d, b) < 0


def _ring(points):
    if not points:
        return []
    polygon = [tuple(int(Fraction(axis)*_SCALE) for axis in point) for point in points]
    if polygon[0] == polygon[-1]:
        polygon.pop()
    _require(3 <= len(polygon) <= 100 and len(set(polygon)) == len(polygon),
             '边界需包含 3 至 100 个不同的拐点。')
    _require(all(abs(x) < 180*_SCALE and abs(y) < 90*_SCALE for x, y in polygon)
             and max(x for x, _ in polygon)-min(x for x, _ in polygon) < 180*_SCALE,
             '请检查经纬度顺序和范围，不支持跨日期变更线或极点的地块。')
    # Reject self-crossings, nonadjacent touches and collinear backtracking.
    for i, (a, b) in enumerate(_edges(polygon)):
        for j, (c, d) in enumerate(_edges(polygon)):
            if i == j:
                continue
            _require(c in (a, b) or _cross(a, b, c) or not _between(a, b, c),
                     '边界存在重叠或相接的线段，请检查拐点顺序。')
            if j > i:
                _require(not _crosses(a, b, c, d), '边界存在交叉，请沿地块边缘顺序录入。')
    return polygon


def _inside(point, ring):
    inside = False
    for a, b in _edges(ring):
        cross = _cross(a, b, point)
        if not cross and _between(a, b, point):
            return True
        if (a[1] > point[1]) != (b[1] > point[1]) and (cross > 0) == (b[1] > a[1]):
            inside = not inside
    return inside


def _covered(permit, change):
    """A connecting edge can leave a concave parcel even if its ends lie inside."""
    for a, b in _edges(change):
        if not _inside(a, permit):
            return False
        cuts = [a, b]
        for c, d in _edges(permit):
            if _crosses(a, b, c, d):
                return False
            if not _cross(a, b, c) and _between(a, b, c):
                cuts.append(c)
        cuts = sorted(set(cuts))
        for p, q in zip(cuts, cuts[1:]):
            middle = (Fraction(p[0]+q[0], 2), Fraction(p[1]+q[1], 2))
            if not _inside(middle, permit):
                return False
    return True


def _kind(app, task):
    return (_business(app, task.business_key).get('sheet') or {}).get('code')


def _plan(task):
    facts = submitted(task)
    return {key: facts[key] for key in ('plan_ref', 'scope', 'planned_area', 'method',
                                         'start_at', 'end_at', 'work_log', 'variance') if facts.get(key)}


def _rights(app, task, p):
    kind = _kind(app, task)
    if kind == 'harvest':
        plan = _plan(task)
        # Only the production manager or the workspace admin may attest to
        # an external authorization. Archived tasks keep their signed steps.
        author = _responsible(app, _business(app, task.business_key)['steps'][2])
        return bool(plan.get('plan_ref') and plan.get('scope') and
                    (p.role == 'admin' or (author and author['user_id'] == p.user_id)))
    return bool(kind == 'patrol' and task.status == 'in_progress' and task.accepted_by == p.user_id
                and _current(app, task)[2]['user_id'] == p.user_id)


def _records(p, app, task):
    return select(IndustryPermitRecord).filter_by(workspace_id=p.workspace_id, app_id=app['id'],
                                                   task_id=task.id).order_by(IndustryPermitRecord.revision.desc())


def _approvals(db, p, app, task):
    """Scope by the exact object, then authorize both ends under their own releases."""
    record = IndustryPermitRecord
    query = select(record, IndustryTask).join(IndustryTask, IndustryTask.id == record.task_id).where(
        record.workspace_id == p.workspace_id, record.app_id == app['id'],
        record.action.in_(('register', 'withdraw')),
        IndustryTask.workspace_id == p.workspace_id, IndustryTask.app_id == app['id'],
        IndustryTask.subject == task.subject)
    # A linked patrol has a confirmed dossier. In an unlinked one the name
    # is only a search hint: a person must select an individual approval.
    dossier = IndustryObjectRecord
    link = db.scalar(select(dossier).filter_by(workspace_id=p.workspace_id, app_id=app['id'], task_id=task.id))
    if link and link.origin_id:
        siblings = select(dossier.task_id).filter_by(
            workspace_id=p.workspace_id, app_id=app['id'], root_id=link.root_id)
        query = query.where((record.task_id == link.root_id) | record.task_id.in_(siblings))
    pairs = db.execute(query.order_by(record.created_at.desc(), record.revision.desc()))
    versions = {app['release_id']: app}
    latest, permits = {}, {}
    for entry, source in pairs:
        if source.release_id not in versions:
            try:
                versions[source.release_id] = load_app(db, p, app['id'], release_id=source.release_id)
            except HTTPException as error:
                if error.status_code != 404:
                    raise
                versions[source.release_id] = None
        pinned = versions[source.release_id]
        if not pinned or _kind(pinned, source) != 'harvest':
            continue
        latest[source.id] = max(entry.revision, latest.get(source.id, 0))
        if entry.action == 'register':
            permits[entry.id] = dict(**entry.data, id=entry.id, revision=entry.revision,
                                     task_id=source.id, title=source.title, plan=_plan(source))
    for entry in permits.values():
        entry['current'] = entry['revision'] == latest[entry['task_id']]
    return permits


def verify_comparison(db, p, app, task, revision, answers):
    # The task and permit writers hold the same instance lock. Never infer that
    # the signer saw a later comparison just because the task did not change.
    latest = db.scalar(_records(p, app, task).limit(1))
    if not latest and revision is None:
        return  # The patrol was documented manually.
    _require(latest and latest.action == 'compare' and latest.revision == revision,
             '请核对最新的图斑比对结果，再提交。', 409)
    basis = (answers or {}).get('basis', '')
    if basis and latest.revision > 1:
        for prior in db.scalars(_records(p, app, task).where(IndustryPermitRecord.revision < latest.revision)):
            previous = prior.data.get('basis')
            _require(not previous or previous == latest.data['basis'] or previous not in basis,
                     '依据仍含旧比对结果，请更新后再提交。', 409)
    original = latest.data.get('permit_id')
    if original:
        current = _approvals(db, p, app, task).get(original)
        _require(current and current['current'], '原批文已变更或撤销，请重新比对。', 409)


def _comparison(body, permit):
    day = _day(body.observed) if body.observed else None
    change = _ring(body.boundary)
    approved = _ring(permit['boundary']) if permit else []
    missing = []
    timing = position = '资料不足'
    if not permit:
        missing.append('作业批文')
    else:
        if day:
            timing = '尚未生效' if day < permit['start'] else '已过期' if day > permit['end'] else '有效期内'
        if approved and change:
            position = '范围内' if _covered(approved, change) else '越界'
        if not approved:
            missing.append('批准边界')
    if not day:
        missing.append('变化日期')
    if not change:
        missing.append('变化边界')
    ref = f"批文 {permit['number']}（{permit['start']} 至 {permit['end']}）" if permit else '未核对批文'
    basis = f"{ref}，变化日期 {day or '待核'}。空间比对为{position}，时间比对为{timing}。"
    if missing:
        basis += '待补充' + '、'.join(missing) + '。'
    if position == '越界' or timing in ('尚未生效', '已过期'):
        basis += '请单独核查变化原因和实际作业记录。'
    elif not missing:
        basis += '仍需现场核实变化原因和作业措施。'
    return dict(permit_id=permit['id'] if permit else None, observed=day, boundary=[list(pt) for pt in body.boundary],
                position=position, timing=timing, basis=basis, plan=permit['plan'] if permit else None)


def _view(db, p, app, task):
    kind = _kind(app, task)
    _require(kind in ('harvest', 'patrol'), '当前任务没有批文比对。', 404)
    records = list(db.scalars(_records(p, app, task)))
    history, candidates = [], []
    if kind == 'patrol':
        permits = _approvals(db, p, app, task)
        candidates = [item for item in permits.values() if item['current']]
    for record in records:
        item = dict(action=record.action, at=record.created_at.isoformat(), revision=record.revision)
        if kind == 'patrol':
            original = record.data['permit_id']
            if original and original not in permits:
                item['restricted'] = True
            else:
                item.update(**record.data, permit={**permits[original], 'plan': record.data['plan']}
                            if original else None)
        else:
            item.update(**record.data)
        history.append(item)
    return dict(kind=kind, can_write=_rights(app, task, p), history=history, candidates=candidates,
                revision=records[0].revision if records else 0,
                plan=_plan(task) if kind == 'harvest' else None,
                can_apply=kind == 'patrol' and task.status == 'in_progress' and
                task.current_step_id == _business(app, task.business_key)['steps'][2]['id'])


@router.get('/{app_id}/tasks/{task_id}/permits')
def read_permits(app_id: str, task_id: str, p: P, db: DB, response: Response):
    response.headers['Cache-Control'] = 'no-store'
    app = load_task_app(db, p, app_id, task_id)
    return _view(db, p, app, _one(db, app, p, task_id))


@router.post('/{app_id}/tasks/{task_id}/permits')
def save_permit(app_id: str, task_id: str,
                body: Annotated[Register | Withdraw | Compare, Field(discriminator='action')],
                p: P, db: DB, response: Response):
    response.headers['Cache-Control'] = 'no-store'
    app = load_task_app(db, p, app_id, task_id, for_write=True)
    task = _one(db, app, p, task_id, lock=True)
    key = str(body.request_id)
    signature = digest({'task': task.id, 'body': body.model_dump(mode='json')})
    receipt = db.scalar(select(IndustryPermitRecord).filter_by(workspace_id=p.workspace_id,
                        app_id=app_id, request_id=key))
    if receipt:
        _require(receipt.actor_id == p.user_id and receipt.request_hash == signature,
                 '该请求已用于其他登记，请刷新后核对。', 409)
        return _view(db, p, app, task)
    _require(_rights(app, task, p), '请核对批准计划或使用相应岗位的账号。', 403)
    latest = db.scalar(_records(p, app, task).limit(1))
    revision = latest.revision if latest else 0
    _require(body.version == task.version and body.revision == revision,
             '任务或比对记录已更新，请刷新后核对。', 409)
    kind = _kind(app, task)
    if isinstance(body, Compare):
        _require(kind == 'patrol', '请选择巡护任务。')
        permit = None
        if body.permit_id:
            permit = _approvals(db, p, app, task).get(str(body.permit_id))
            _require(permit and permit['current'], '批文已变更或不可用，请刷新并重新选择。', 409)
        data = _comparison(body, permit)
    else:
        _require(kind == 'harvest', '请选择抚育采伐作业。')
        reason = body.reason.strip()
        _require(not latest or reason, '请说明更正或撤销原因。')
        if isinstance(body, Withdraw):
            _require(latest and latest.action == 'register', '没有可撤销的登记。', 409)
            data = dict(reason=reason)
        else:
            _require(body.verified and body.number.strip(), '请核对批文编号和原件。')
            start, end = _day(body.start), _day(body.end)
            _require(start <= end, '有效期结束日期不能早于开始日期。')
            _ring(body.boundary)
            data = dict(number=body.number.strip(), start=start, end=end,
                        boundary=[list(pt) for pt in body.boundary], reason=reason)
    db.add(IndustryPermitRecord(workspace_id=p.workspace_id, app_id=app_id, task_id=task.id,
           request_id=key, request_hash=signature, actor_id=p.user_id, revision=revision+1,
           action=body.action, data=data))
    audit(db, p, 'industry.permit.'+body.action, task.id,
          dict(app_id=app_id, release_id=task.release_id, revision=revision+1, content=digest(data)))
    db.flush()
    result = _view(db, p, app, task)
    db.commit()
    return result

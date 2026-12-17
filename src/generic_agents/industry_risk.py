"""Versioned patrol forecasts and human-authorized assignments."""
from datetime import timedelta
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import Field, StrictBool
from sqlalchemy import ForeignKey, Index, String, UniqueConstraint, select
from sqlalchemy.orm import Mapped, mapped_column

from .contracts import Contract, digest
from .industry_automation import enqueue
from .industry_preview import load_app
from .industry_risk_plan import Plan, forecast, local_time
from .industry_sheets import IndustrySheet, create_sheet, submitted
from .industry_task_models import IndustryTask
from .industry_tasks import DB, P, _responsible
from .models import Base, Payload, Row, Scoped, now
from .services import audit
from .setup_trial import _edges

router = APIRouter(prefix='/api/industry-apps/{app_id}/risk')


class IndustryRiskPlan(Row, Scoped, Payload, Base):
    """Append-only revision or confirmation pointing to its durable patrol task."""
    __tablename__ = 'industry_risk_plans'
    __table_args__ = (
        UniqueConstraint('workspace_id', 'app_id', 'request_id'),
        Index('ix_industry_risk_revision', 'app_id', 'release_id', 'created_at'),
    )
    app_id: Mapped[str] = mapped_column(ForeignKey('domain_instances.id'))
    release_id: Mapped[str] = mapped_column(ForeignKey('domain_instance_releases.id'))
    actor_id: Mapped[str] = mapped_column(ForeignKey('users.id'))
    request_id: Mapped[str] = mapped_column(String(36))
    task_id: Mapped[str | None] = mapped_column(ForeignKey('industry_tasks.id'), unique=True)


class Revision(Contract):
    release_id: UUID
    request_id: UUID
    previous: UUID | None
    plan: Plan
    prepare: StrictBool


class Confirm(Contract):
    release_id: UUID
    request_id: UUID
    previous: UUID
    index: int = Field(ge=0, le=5, strict=True)
    recipient: UUID
    accept: StrictBool


def _context(db, p, app_id, body=None):
    app = load_app(db, p, app_id, for_write=body is not None)
    businesses = {(b.get('sheet') or {}).get('code'): b for b in app['businesses']}
    risk, patrol = businesses.get('risk'), businesses.get('patrol')
    if not risk or app.get('execution') != 'agents':
        raise HTTPException(404, '当前应用未开通火险预判。')
    duty = _responsible(app, risk['steps'][-1])
    can_edit = bool(duty and duty['user_id'] == p.user_id)
    if body and not can_edit:
        raise HTTPException(403, '请由防火值班负责人安排巡护。')
    if body and str(body.release_id) != app['release_id']:
        raise HTTPException(409, '业务已更新，请重新打开工作台。')
    owner = patrol and _responsible(app, patrol['steps'][0])
    return app, patrol, owner, can_edit


def _records(app, p):
    return select(IndustryRiskPlan).where(
        IndustryRiskPlan.workspace_id == p.workspace_id,
        IndustryRiskPlan.app_id == app['id']).order_by(IndustryRiskPlan.created_at.desc())


def _latest(app, p, db):
    return db.scalar(_records(app, p).where(
        IndustryRiskPlan.release_id == app['release_id'], IndustryRiskPlan.task_id.is_(None)).limit(1))


def _evidence(db, app, p):
    from .industry_observation import _read
    key = next(b['key'] for b in app['businesses'] if (b.get('sheet') or {}).get('code') == 'risk')
    signals, subjects, history = {}, [], []
    for item in _read(db, p, app, business_key=key):
        point = item['subject']
        if point not in subjects and len(point) <= 40:
            subjects.append(point)
        if item['verdict'] == 'alarm':
            signals[point] = ['监测异常待核对']
    tasks = (_records(app, p).add_columns(IndustryTask)
             .join(IndustryTask, IndustryRiskPlan.task_id == IndustryTask.id)
             .where(IndustryTask.workspace_id == p.workspace_id, IndustryTask.app_id == app['id']).limit(40))
    reviewed = set()
    for row, task in db.execute(tasks):
        info = row.data['summary']
        answers = submitted(task)
        outcome = answers.get('disposal') or answers.get('finding')
        state = {'pending': '待签收', 'in_progress': '办理中', 'completed': '已归档'}[task.status]
        history.append(dict(task_id=task.id, outcome=outcome, state=state, **info))
        # A multi-stop report cannot be ascribed to a single parcel.
        if outcome and len(info['stops']) == 1 and row.release_id == app['release_id']:
            point = info['stops'][0]
            if point not in reviewed and outcome in ('发现问题', '待补查', '跟踪整改', '补充核查'):
                signals.setdefault(point, []).append('上次巡护仍需跟踪')
            reviewed.add(point)
    return signals, subjects, history


def _basis(plan, signals):
    return digest({z.name: signals.get(z.name, []) for z in plan.zones})


@router.get('')
def read(app_id: str, db: DB, p: P):
    app, patrol, owner, can_edit = _context(db, p, app_id)
    current = _latest(app, p, db)
    signals, subjects, history = _evidence(db, app, p)
    stale = bool(current and current.data['results'] and
                 current.data['basis'] != _basis(Plan(**current.data['plan']), signals))
    return dict(can_edit=can_edit, release_id=app['release_id'], stale=stale,
                recipient=owner and owner['user_id'], subjects=subjects,
                role=patrol and patrol['steps'][0]['role'],
                current=current and dict(id=current.id, plan=current.data['plan'],
                                         results=[] if stale else current.data['results']),
                history=history)


def _revision(app, db, p, body):
    signature = digest(body.model_dump(mode='json'))
    saved = db.scalar(_records(app, p).where(IndustryRiskPlan.request_id == str(body.request_id)))
    if saved:
        if saved.actor_id != p.user_id or saved.data['signature'] != signature:
            raise HTTPException(409, '此操作已变更，请重新读取。')
        return saved, None
    current = _latest(app, p, db)
    if (current.id if current else None) != (str(body.previous) if body.previous else None):
        raise HTTPException(409, '已有更新的安排，请重新读取后核对。')
    return IndustryRiskPlan(workspace_id=p.workspace_id, app_id=app['id'], actor_id=p.user_id,
                            release_id=app['release_id'], request_id=str(body.request_id),
                            data={'signature': signature}), current


def _save(row, db, p, **data):
    row.data = {**row.data, **data}
    db.add(row)
    db.flush()
    audit(db, p, 'industry.risk.dispatch' if row.task_id else 'industry.risk.save', row.id,
          {'app_id': row.app_id, 'release_id': row.release_id, 'task_id': row.task_id})
    db.commit()


@router.post('')
def save(app_id: str, body: Revision, db: DB, p: P):
    app, *_ = _context(db, p, app_id, body)
    row, _ = _revision(app, db, p, body)
    if not row.id:
        if any(len(w.forecasts) != len(body.plan.zones) for w in body.plan.windows):
            raise HTTPException(422, '请逐区核对气象预报。')
        signals, _, _ = _evidence(db, app, p)
        results = forecast(body.plan, now(), signals) if body.prepare else []
        _save(row, db, p, plan=body.plan.model_dump(mode='json'), results=results,
              basis=_basis(body.plan, signals))
    return {'id': row.id}


def _instructions(route, plan):
    lines = [f"{route['start'].replace('T', ' ')} 至 {route['end'].replace('T', ' ')}",
             '路线　' + ' → '.join(route['path']),
             f"往返约 {route['minutes']} 分钟，含每处停留 {plan['dwell']} 分钟。",
             f"预报　{plan['source']}　{plan['issued'].replace('T', ' ')}"]
    for item in route['places']:
        details = [item.get('omitted') or item['frequency'], *item['reasons']]
        if item['missing']:
            details.append('待核对' + '、'.join(item['missing']))
        details.append('检查' + item['camera'] if item['camera'] else '检查视频覆盖')
        lines.append(item['name'] + '　' + '，'.join(details))
    return '\n'.join(lines)


@router.post('/confirm')
def dispatch(app_id: str, body: Confirm, db: DB, p: P):
    app, patrol, owner, _ = _context(db, p, app_id, body)
    receipt, current = _revision(app, db, p, body)
    if receipt.id:
        return {'task_id': receipt.task_id}
    if not body.accept or not patrol or not owner or str(body.recipient) != owner['user_id']:
        raise HTTPException(409, '请先核对巡护负责人并确认派发。')
    if not current or body.index >= len(current.data['results']):
        raise HTTPException(409, '请先生成巡护路线。')
    signals, _, _ = _evidence(db, app, p)
    if current.data['basis'] != _basis(Plan(**current.data['plan']), signals):
        raise HTTPException(409, '监测或巡护反馈有更新，请重新生成建议。')
    route = current.data['results'][body.index]
    start, end = local_time(route['start']), local_time(route['end'])
    if not route['stops'] or max(now(), start) + timedelta(minutes=route['minutes']) > end:
        raise HTTPException(409, '当前时段无法完成巡护，请调整道路或时段后重新预判。')
    # One patrol team per published app. Avoid double-booking even across edits
    # and releases. Local timestamps use canonical ISO minute precision.
    summary = IndustryRiskPlan.data['summary']
    conflict = db.scalar(_records(app, p).where(
        IndustryRiskPlan.task_id.is_not(None),
        summary['start'].astext < route['end'], summary['end'].astext > route['start']).limit(1))
    if conflict:
        raise HTTPException(409, '此时段已有巡护任务，请查看已派巡护或调整时段。')
    steps = patrol['steps']
    _edges(steps)
    task = IndustryTask(workspace_id=p.workspace_id, app_id=app_id, release_id=app['release_id'],
                        business_key=patrol['key'], created_by=p.user_id,
                        title='防火巡护 · ' + route['start'].replace('T', ' '),
                        subject='、'.join(route['stops'])[:300],
                        description=_instructions(route, current.data['plan']),
                        urgent=any(item['warning'] for item in route['places']),
                        current_step_id=steps[0]['id'])
    db.add(task)
    db.flush()
    create_sheet(db, p, app, task, None)
    db.flush()
    sheet = db.scalar(select(IndustrySheet).where(IndustrySheet.task_id == task.id))
    if sheet:
        sheet.draft = {'route': (' → '.join(route['path']) + '，重点检查' + task.subject)[:600]}
    enqueue(db, app, task)
    receipt.task_id = task.id
    audit(db, p, 'industry.task.create', task.id, {'app_id': app_id, 'release_id': task.release_id,
                                                   'request_id': receipt.request_id, 'status': task.status})
    _save(receipt, db, p, ref=current.id, index=body.index,
          summary={k: route[k] for k in ('start', 'end', 'stops', 'minutes')})
    return {'task_id': task.id}

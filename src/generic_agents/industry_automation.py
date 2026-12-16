"""Durable step queue for an immutable, explicitly authorized application."""
from copy import deepcopy
from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, HTTPException, Response
from pydantic import Field, StrictBool
from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint, func, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .contracts import Contract, digest
from .industry_preview import (_ACTIVE, _AGENT_SCHEMA, _app, _assign_agents, load_app)
from .industry_task_models import IndustryTask
from .models import Base, DomainInstance, InstanceRelease, Row, Scoped, now, uid
from .services import audit, require, scoped
from .setup_api import DB, P

router = APIRouter(prefix='/api/industry-apps')


PRIOR_DAYS = 365


class IndustryAutomation(Row, Scoped, Base):
    __tablename__ = 'industry_automation'
    app_id: Mapped[str] = mapped_column(ForeignKey('domain_instances.id'), unique=True)
    release_id: Mapped[str] = mapped_column(ForeignKey('domain_instance_releases.id'), unique=True)
    owner_id: Mapped[str] = mapped_column(ForeignKey('users.id'))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    reasoning_model_id: Mapped[str | None] = mapped_column(ForeignKey('capabilities.id'))
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    issue: Mapped[str | None] = mapped_column(String(200))


class IndustryWork(Row, Scoped, Base):
    __tablename__ = 'industry_work'
    __table_args__ = (UniqueConstraint('task_id', 'step_id'),
                      Index('ix_industry_work_queue', 'workspace_id', 'release_id', 'state', 'created_at'))
    app_id: Mapped[str] = mapped_column(ForeignKey('domain_instances.id'))
    release_id: Mapped[str] = mapped_column(ForeignKey('domain_instance_releases.id'))
    task_id: Mapped[str] = mapped_column(ForeignKey('industry_tasks.id'))
    step_id: Mapped[str] = mapped_column(String(256))
    agent: Mapped[str] = mapped_column(String(40))
    state: Mapped[str] = mapped_column(String(20), default='queued')
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    waiting: Mapped[dict] = mapped_column(JSONB, default=dict)
    supplied: Mapped[dict] = mapped_column(JSONB, default=dict)
    receipt: Mapped[dict] = mapped_column(JSONB, default=dict)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class IndustryAlarm(Row, Scoped, Base):
    __tablename__ = 'industry_alarms'
    __table_args__ = (UniqueConstraint('release_id', 'signal_id'),)
    release_id: Mapped[str] = mapped_column(ForeignKey('domain_instance_releases.id'))
    signal_id: Mapped[str] = mapped_column(String(256))
    task_id: Mapped[str] = mapped_column(ForeignKey('industry_tasks.id'))


def authorize(db, p, instance, release):
    db.add(IndustryAutomation(workspace_id=p.workspace_id, app_id=instance.id,
                              release_id=release.id, owner_id=p.user_id))
    audit(db, p, 'industry.automation.authorized', instance.id, {'release_id': release.id})
    db.flush()


def settings_for(db, app, workspace):
    opt = db.scalar(select(IndustryAutomation).where(
        IndustryAutomation.app_id == app['id'], IndustryAutomation.workspace_id == workspace,
        IndustryAutomation.release_id == (app.get('active_release_id') or app['release_id'])))
    if not opt:
        raise HTTPException(409, '该应用没有启用智能体办理。')
    return opt


def is_agent(app, step):
    return app.get('execution') == 'agents' and step['agent'] != '人工确认'


def work_for(db, row):
    return db.scalar(select(IndustryWork).where(
        IndustryWork.task_id == row.id, IndustryWork.workspace_id == row.workspace_id,
        IndustryWork.app_id == row.app_id, IndustryWork.release_id == row.release_id,
        IndustryWork.step_id == row.current_step_id))


def enqueue(db, app, row):
    if app.get('execution') != 'agents' or not row.current_step_id:
        return
    from .industry_tasks import _current
    step = _current(app, row)[1]
    if is_agent(app, step) and not work_for(db, row):
        db.add(IndustryWork(workspace_id=row.workspace_id, app_id=row.app_id, release_id=row.release_id,
                            task_id=row.id, step_id=step['id'], agent=step['agent']))
        db.flush()


def describe_work(db, app, p, row, result):
    if app.get('execution') != 'agents' or not row.current_step_id:
        return result
    work = work_for(db, row)
    if work is None:
        return result
    opt = settings_for(db, app, row.workspace_id)
    state = work.state if opt.enabled else 'paused'
    message = {'queued':'等待办理', 'paused':'自动办理已暂停'}.get(state, work.waiting.get('message', ''))
    retry = state == 'failed' and (result['can_handle'] or p.role == 'admin')
    result['automation'] = dict(agent=work.agent, state=state, message=message,
                                missing=work.waiting.get('missing', []), can_retry=retry)
    result['can_handle'] = result['can_handle'] and state == 'needs_input'
    return result


def gate(db, app, p, row, body, step, actor):
    if not is_agent(app, step):
        if body.action == 'retry':
            raise HTTPException(409, '当前步骤由人员办理。')
        return None
    work = work_for(db, row)
    if not work or not settings_for(db, app, row.workspace_id).enabled:
        raise HTTPException(409, '自动办理未开启。')
    if body.action == 'retry':
        if actor['user_id'] != p.user_id and p.role != 'admin':
            raise HTTPException(403, '请由负责人重试。')
        if work.state != 'failed' or row.accepted_by or body.model_fields_set - {'action','version','request_id','step_id'}:
            raise HTTPException(409, '请刷新后核对办理状态。')
        work.state, work.waiting = 'queued', {}
    elif work.state != 'needs_input':
        raise HTTPException(409, '当前步骤由智能体办理，请刷新查看进度。')
    return work


class Change(Contract):
    enabled: StrictBool
    revision: int = Field(strict=True, ge=1)
    reasoning_model_id: UUID | None = None


def summary(db, app, p, opt):
    from .industry_reasoning import reasoning_models
    q = select(IndustryWork.state, func.count()).where(IndustryWork.workspace_id == p.workspace_id,
        IndustryWork.app_id == app['id']).group_by(IndustryWork.state)
    counts = dict(db.execute(q).all())
    learned = db.scalar(select(func.count()).select_from(IndustryWork).where(
        IndustryWork.workspace_id == p.workspace_id, IndustryWork.app_id == app['id'],
        IndustryWork.receipt.has_key('experience_id')))
    alerts = db.scalar(select(func.count(IndustryAlarm.task_id.distinct())).select_from(IndustryAlarm).where(
        IndustryAlarm.workspace_id == p.workspace_id, IndustryAlarm.task_id.in_(
            select(IndustryTask.id).where(IndustryTask.workspace_id == p.workspace_id,
                                           IndustryTask.app_id == app['id']))))
    return dict(enabled=opt.enabled, revision=opt.revision, processed=counts.get('complete',0),
                waiting=counts.get('needs_input',0), failed=counts.get('failed',0), learned=learned,
                automatic_alerts=alerts, queued=counts.get('queued',0), issue=opt.issue,
                checked_at=opt.checked_at, reasoning_model_id=opt.reasoning_model_id,
                models=reasoning_models(db,p))


@router.get('/{app_id}/automation')
def read_settings(app_id: str, p: P, db: DB, response: Response):
    require(p, 'admin')
    response.headers['Cache-Control'] = 'no-store'
    app = load_app(db, p, app_id)
    return summary(db, app, p, settings_for(db, app, p.workspace_id))


@router.post('/{app_id}/automation')
def configure(app_id: str, body: Change, p: P, db: DB, response: Response):
    require(p, 'admin')
    response.headers['Cache-Control'] = 'no-store'
    # The instance lock serializes grants, publication and workers. Read the
    # current switch under it before deciding whether this strictly revokes.
    scoped(db, DomainInstance, app_id, p, True)
    app = load_app(db, p, app_id)
    opt = settings_for(db, app, p.workspace_id)
    if opt.revision != body.revision:
        raise HTTPException(409,'设置已变化，请重新读取。')
    target = opt.reasoning_model_id
    if 'reasoning_model_id' in body.model_fields_set:
        target = str(body.reasoning_model_id) if body.reasoning_model_id else None
    stopping = opt.enabled and not body.enabled
    removing = opt.reasoning_model_id is not None and target is None
    if ((stopping and target == opt.reasoning_model_id)
            or (removing and (not body.enabled or opt.enabled))):
        # Archiving the source or disabling staff must not prevent revocation.
        # Do not adopt a new execution owner or clear an unresolved failure.
        from .instance_observation_catalog import ensure_current_principal
        from .setup_content_review import _lock_actor
        _lock_actor(db, p)
        ensure_current_principal(db, p)
    else:
        load_app(db, p, app_id, for_write=True)
        if target and 'reasoning_model_id' in body.model_fields_set:
            from .industry_reasoning import reasoning_models
            if not any(item['id'] == target for item in reasoning_models(db,p)):
                raise HTTPException(422, '该研判模型尚未授权或已停用。')
        opt.owner_id, opt.issue = p.user_id, None
    opt.enabled, opt.reasoning_model_id, opt.revision = body.enabled, target, opt.revision+1
    audit(db, p, 'industry.automation.changed', app_id, dict(enabled=body.enabled,
          release_id=app['release_id'], revision=opt.revision, model_id=opt.reasoning_model_id))
    result = summary(db, app, p, opt)
    db.commit()
    return result


class Upgrade(Contract):
    release_id: UUID


@router.post('/{app_id}/enable-agents')
def enable_agents(app_id: str, body: Upgrade, p: P, db: DB, response: Response):
    """Upgrade an empty release only. Retain the immutable original and its grants."""
    require(p, 'admin')
    response.headers['Cache-Control'] = 'no-store'
    old = load_app(db, p, app_id, for_write=True)
    instance = scoped(db, DomainInstance, app_id, p, True)
    previous = scoped(db, InstanceRelease, str(body.release_id), p, True)
    if old.get('execution') == 'agents' and instance.data.get('previous') == previous.id:
        return old
    if old.get('execution') or old['release_id'] != previous.id or previous.actor_id != p.user_id:
        raise HTTPException(409, '请重新核对原应用和创建人。')
    if db.scalar(select(IndustryTask.id).where(IndustryTask.app_id == instance.id).limit(1)):
        raise HTTPException(409, '已有办理记录，请另行生成应用。')
    frozen = deepcopy(previous.data['snapshot'])
    for business in frozen['businesses']:
        _assign_agents(business['steps'])
    human = {s['role'] for b in frozen['businesses'] for s in b['steps'] if s['agent']=='人工确认'}
    frozen['roles'] = {k:v for k,v in frozen['roles'].items() if k in human}
    frozen['schema'] = _AGENT_SCHEMA
    from .industry_publication import record_context
    signature = digest(frozen)
    frozen['publication'] = {'context': record_context(db, p.workspace_id)}
    release = InstanceRelease(id=uid(), workspace_id=p.workspace_id, instance_id=app_id, actor_id=p.user_id,
        status=_ACTIVE, release_number=previous.release_number+1, configuration_hash=digest(frozen),
        data={**previous.data, 'snapshot':frozen})
    db.add(release)
    db.flush()
    instance.namespace = 'industry_' + instance.id.replace('-', '')
    instance.status, instance.active_release_id = _ACTIVE, release.id
    instance.data = {**instance.data, 'scope':_AGENT_SCHEMA, 'basis_hash':release.configuration_hash,
                     'content_hash':signature, 'previous':previous.id,
                     'release_id':release.id, 'number':release.release_number,
                     'members':sorted({v['user_id'] for v in frozen['roles'].values()})}
    authorize(db, p, instance, release)
    result = _app(instance, release, p)
    db.commit()
    return result

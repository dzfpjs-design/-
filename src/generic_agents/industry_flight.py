"""Explicit trial exercises. No SDK, equipment ledger, jobs or flight evidence.

Use the existing simulator's static dock profile only. Its mutable SQLite
ledger cannot participate in the task's PostgreSQL transaction or enforce
trial roles. Here the task, exercise, receipt and audit commit together.
"""
from math import ceil
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Response
from pydantic import Field
from sqlalchemy import CheckConstraint, ForeignKey, String, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .contracts import Contract, digest
from .device_simulator_v175 import _profiles
from .industry_preview import load_app
from .industry_task_models import IndustryTaskRequest
from .industry_tasks import DB, P, _current, _one, _stamp
from .models import Base, Row, Scoped, now
from .services import audit

router = APIRouter(prefix='/api/industry-apps')


class IndustryFlight(Row, Scoped, Base):
    __tablename__ = 'industry_flights'
    __table_args__ = (
        CheckConstraint("scenario IN ('normal','grounded','lost_link','low_battery')"),
        CheckConstraint("status IN ('planned','flying','grounded','lost_link','low_battery','returning','ended')"),
    )
    app_id: Mapped[str] = mapped_column(ForeignKey('domain_instances.id'))
    release_id: Mapped[str] = mapped_column(ForeignKey('domain_instance_releases.id'))
    task_id: Mapped[str] = mapped_column(ForeignKey('industry_tasks.id'), unique=True)
    step_id: Mapped[str] = mapped_column(String(256))
    scenario: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(20))
    plan: Mapped[dict] = mapped_column(JSONB)
    history: Mapped[list] = mapped_column(JSONB)


class FlightCommand(Contract):
    request_id: UUID
    version: int = Field(strict=True, ge=1, le=2147483647)
    step_id: str = Field(min_length=1, max_length=256, pattern=r'^[^\x00]*$')
    action: Literal['plan', 'start', 'return', 'finish']
    scenario: Literal['normal', 'grounded', 'lost_link', 'low_battery'] | None = None


def _plan():
    dock = next(item for item in _profiles() if item['id'] == 'sim-dock-01')
    limits = dock['simulation_assumptions']
    # Fixed fictional distance. A free-text task subject is not a GPS fix.
    distance, speed, observation = 1200, min(10, limits['speed_m_s_max']), 60
    duration = ceil(2 * distance / speed + observation)
    remaining = limits['initial_battery_percent'] - duration / limits['mission_duration_seconds_max'] * 80
    if duration > limits['mission_duration_seconds_max'] or remaining < limits['minimum_dispatch_battery_percent']:
        raise HTTPException(409, '演练航程超过模拟机型的可用续航。')
    return dict(distance_m=distance, speed_m_s=speed, observation_seconds=observation,
                duration_seconds=duration, estimated_remaining_percent=round(remaining),
                limitations='按虚拟距离估算，未核对真实位置、天气或空域。')


_START = {
    'normal': ('flying', '模拟到达观察点，完成观察后请模拟返航。'),
    'grounded': ('grounded', '模拟起飞自检失败，未离地。请结束演练，继续人工核查。'),
    'lost_link': ('lost_link', '模拟通信中断，无法确认位置。请演练预设的失联返航。'),
    'low_battery': ('low_battery', '模拟电量不足，已停止观察。请模拟返航。'),
}
_NEXT = {
    ('planned', 'finish'): ('ended', '已取消模拟计划，未起飞。'),
    ('grounded', 'finish'): ('ended', '模拟无人机未起飞，演练已结束。'),
    ('flying', 'return'): ('returning', '模拟无人机正在返航。'),
    ('lost_link', 'return'): ('returning', '模拟执行预设返航，等待恢复通信并确认降落。'),
    ('low_battery', 'return'): ('returning', '模拟无人机因电量不足提前返航。'),
    ('returning', 'finish'): ('ended', '模拟无人机已回到机库，演练结束。请继续人工核查。'),
}


def _transition(status, scenario, action):
    if status == 'planned' and action == 'start':
        return _START[scenario]
    if status == 'returning' and scenario == 'lost_link' and action == 'finish':
        return 'ended', '模拟通信已恢复，无人机已回到机库。请继续人工核查。'
    result = _NEXT.get((status, action))
    if not result:
        raise HTTPException(409, '当前演练进度不支持此操作，请刷新任务。')
    return result


def _find(db, p, app, row):
    if (row.workspace_id, row.app_id, row.release_id) != (p.workspace_id, app['id'], app['release_id']):
        return None
    return db.scalar(select(IndustryFlight).where(
        IndustryFlight.workspace_id == p.workspace_id, IndustryFlight.app_id == app['id'],
        IndustryFlight.release_id == app['release_id'], IndustryFlight.task_id == row.id))


def _summary(flight):
    if flight is None:
        return None
    observed = any(item['status'] == 'flying' for item in flight.history)
    return dict(simulated=True, field_verified=False, scenario=flight.scenario, status=flight.status,
                plan=flight.plan, history=flight.history, message=flight.history[-1]['message'],
                observation='模拟观察点视野部分被遮挡，仍需人员核实。' if observed else None)


def flight_summary(db, p, app, row):
    """Read-only for a task already authorized by load_app, including archives."""
    return _summary(_find(db, p, app, row))


@router.post('/{app_id}/tasks/{task_id}/flight')
def exercise(app_id: str, task_id: str, body: FlightCommand, p: P, db: DB, response: Response):
    from .industry_coordination import require_flight

    response.headers['Cache-Control'] = 'no-store'
    app = load_app(db, p, app_id, for_write=True)
    row = _one(db, app, p, task_id, lock=True)
    request_id = str(body.request_id)
    signature = digest({'flight_task': row.id, 'body': body.model_dump(mode='json')})
    receipt = db.scalar(select(IndustryTaskRequest).where(
        IndustryTaskRequest.workspace_id == p.workspace_id,
        IndustryTaskRequest.app_id == app['id'], IndustryTaskRequest.request_id == request_id))
    flight = _find(db, p, app, row)
    if receipt:
        if receipt.actor_id != p.user_id or receipt.task_id != row.id or receipt.request_hash != signature:
            raise HTTPException(409, '此请求已用于其他操作，请刷新任务。')
        # Re-read after a lost reply, even after handoff. Never re-run an action.
        return dict(version=row.version, flight=_summary(flight))
    if row.status != 'in_progress':
        raise HTTPException(409, '仅可在当前步骤签收后、提交前进行演练。')
    _, step, actor = _current(app, row)
    if actor['user_id'] != p.user_id or row.accepted_by != p.user_id:
        raise HTTPException(403, '请由当前步骤的签收人操作。')
    if body.version != row.version or body.step_id != step['id'] or flight and flight.step_id != step['id']:
        raise HTTPException(409, '任务进度已更新，请刷新后重试。')
    require_flight(db, app, row)
    if (body.action == 'plan') != (body.scenario is not None):
        raise HTTPException(422, '请仅在创建计划时选择演练情形。')
    if body.action == 'plan':
        if flight:
            raise HTTPException(409, '此任务已有演练记录，请刷新查看。')
        flight = IndustryFlight(workspace_id=p.workspace_id, app_id=app['id'], release_id=app['release_id'],
                                task_id=row.id, step_id=step['id'], scenario=body.scenario, plan=_plan(),
                                status='planned', history=[])
        message = '已按虚拟距离生成往返计划，等待确认模拟。'
        db.add(flight)
    else:
        if not flight:
            raise HTTPException(409, '请先生成模拟计划。')
        flight.status, message = _transition(flight.status, flight.scenario, body.action)
    row.version += 1
    flight.history = [*flight.history, dict(action=body.action, status=flight.status, message=message,
                                           username=actor['username'], at=_stamp(now()))]
    db.add(IndustryTaskRequest(workspace_id=p.workspace_id, app_id=app['id'], task_id=row.id,
                               actor_id=p.user_id, request_id=request_id, request_hash=signature))
    audit(db, p, 'industry.flight.' + body.action, row.id,
          dict(app_id=app['id'], request_id=request_id, step_id=step['id'], version=row.version,
               simulated=True, scenario=flight.scenario, status=flight.status))
    result = dict(version=row.version, flight=_summary(flight))
    db.commit()
    return result

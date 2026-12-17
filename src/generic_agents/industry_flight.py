"""Separated legacy exercises and trusted aircraft service bindings.

Use the existing simulator's static dock profile only. Its mutable SQLite
ledger cannot participate in the task's PostgreSQL transaction or enforce
trial roles. Here the task, exercise, receipt and audit commit together.
"""
from math import ceil
from typing import Literal, Protocol
from uuid import UUID

from fastapi import APIRouter, HTTPException, Response
from pydantic import Field
from sqlalchemy import CheckConstraint, ForeignKey, String, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .contracts import Contract, digest
from .device_simulator_v175 import _profiles
from .industry_preview import load_task_app
from .industry_task_models import IndustryTask, IndustryTaskRequest
from .industry_tasks import DB, P, _current, _one, _stamp
from .models import Audit, Base, Row, Scoped, now
from .services import audit, require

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
    app = load_task_app(db, p, app_id, task_id, for_write=True)
    if app.get('execution') == 'agents':
        raise HTTPException(409, '请使用当前应用的设备服务。')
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
    if not flight and (_provider(app, p, db) is not None or _last_aircraft_intent(db, row)):
        raise HTTPException(409, '当前任务已绑定设备服务。')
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


# Installed only by trusted server startup code. No web registration, dynamic
# module loading or fallback to the exercise table. Bind each release explicitly.
AircraftAction = Literal['plan', 'start', 'return', 'finish']


class AircraftCommand(Contract):
    route_token: str | None = Field(default=None, pattern=r'^[a-f0-9]{64}$')
    request_id: UUID
    version: int = Field(strict=True, ge=1, le=2147483647)
    step_id: str = Field(min_length=1, max_length=256, pattern=r'^[^\x00]*$')
    action: AircraftAction


class AircraftScope(Contract, frozen=True):
    workspace_id: str
    app_id: str
    release_id: str
    task_id: str
    step_id: str
    user_id: str


class AircraftPlan(Contract):
    distance_m: float = Field(strict=True, ge=0, allow_inf_nan=False)
    duration_seconds: float = Field(strict=True, gt=0, allow_inf_nan=False)
    observation_seconds: float = Field(strict=True, ge=0, allow_inf_nan=False)


class AircraftReading(Contract):
    """Provider asserts the source and binding, never a browser-supplied claim."""
    source: Literal['equipment']
    scope: AircraftScope
    device_id: str = Field(min_length=1, max_length=256)
    last_request_id: UUID | None = None
    device_name: str = Field(min_length=1, max_length=128)
    status: str = Field(min_length=1, max_length=64)
    message: str = Field(min_length=1, max_length=500)
    plan: AircraftPlan | None
    actions: list[AircraftAction] = Field(max_length=4)
    observation: str | None = Field(default=None, max_length=2000)
    route: dict | None = None
    route_token: str | None = Field(default=None, pattern=r'^[a-f0-9]{64}$')


class AircraftProvider(Protocol):
    """Trusted local repository, never an inline controller or network client.

    read must return a fresh, scoped persisted projection or None if offline.
    record_intent must atomically check eligibility and persist the request
    in this transaction. Neither method may commit, start a flight, dispatch
    jobs or contact devices. A separate authorized service owns execution and
    authenticates device reports. Return the durable last_request_id in every
    later snapshot. Only a confirmed terminal state is 'ended'.
    """
    key: str

    def read(self, db, scope: AircraftScope) -> AircraftReading | None: ...

    def record_intent(self, db, scope: AircraftScope, action: AircraftAction, request_id: str) -> None: ...


_PROVIDERS: dict[tuple[str, str, str], AircraftProvider] = {}
_AIRCRAFT_ACTIONS = tuple('industry.aircraft.' + key for key in ('plan', 'start', 'return', 'finish'))
_UNAVAILABLE = '设备服务暂不可用，请稍后刷新任务。'


def register_aircraft_provider(workspace_id, app_id, release_id, provider: AircraftProvider):
    binding = (workspace_id, app_id, release_id)
    if (not all(isinstance(x, str) and x.strip() for x in (*binding, getattr(provider, 'key', None)))
            or not callable(getattr(provider, 'read', None))
            or not callable(getattr(provider, 'record_intent', None)) or binding in _PROVIDERS):
        raise ValueError('请检查设备服务及其应用版本绑定。')
    _PROVIDERS[binding] = provider


def ensure_can_publish(db, p, app, *, handover=False):
    # A live binding cannot change while dispatch owns an action, or while an
    # independent field investigation waits for a matched terminal receipt.
    pending = select(IndustryTask).join(Audit, Audit.object_id == IndustryTask.id).where(
        IndustryTask.workspace_id == p.workspace_id, IndustryTask.app_id == app['id'],
        IndustryTask.release_id == app['release_id'], IndustryTask.status == 'in_progress',
        Audit.workspace_id == p.workspace_id, Audit.action.in_(_AIRCRAFT_ACTIONS),
        Audit.data['app_id'].astext == IndustryTask.app_id,
        Audit.data['release_id'].astext == IndustryTask.release_id,
        Audit.data['step_id'].astext == IndustryTask.current_step_id)
    for row in db.scalars(pending).unique():
        if not handover or not _ended_order(db, p, app, row, _last_aircraft_intent(db, row)):
            raise HTTPException(409, '仍有飞行调度未办结，请先核对设备结束回执。')
    detached = select(IndustryTask).where(
        IndustryTask.workspace_id == p.workspace_id, IndustryTask.app_id == app['id'],
        IndustryTask.release_id == app['release_id'], IndustryTask.status != 'completed',
        IndustryTask.history.contains([{'aircraft_pending': True}]))
    for row in db.scalars(detached):
        require_receipt(db, p, app, row)


def _provider(app, p, db=None):
    # Never issue new commands using a superseded device binding.
    if app.get('active_release_id') and app['active_release_id'] != app['release_id']:
        return None
    provider = _PROVIDERS.get((p.workspace_id, app['id'], app['release_id']))
    if provider is None and db is not None and app.get('execution') == 'agents':
        from .industry_aircraft_gateway import durable_provider
        return durable_provider(db, p, app)
    return provider


def _intents(row):
    return select(Audit).where(
        Audit.workspace_id == row.workspace_id, Audit.object_id == row.id,
        Audit.action.in_(_AIRCRAFT_ACTIONS), Audit.data['app_id'].astext == row.app_id,
        Audit.data['release_id'].astext == row.release_id)


def _last_aircraft_intent(db, row):
    # Pin the device and integration after a restart without treating an audit
    # event as telemetry. Task IDs are globally unique; scope by release too.
    return db.scalar(_intents(row).order_by(
        Audit.data['version'].as_integer().desc(), Audit.created_at.desc()).limit(1))


def _remaining_actions(db, row, state, *, issued=None):
    # A gateway may echo a prior action while the last intent remains
    # outstanding. A fresh web nonce cannot authorize replaying it.
    sent = set(db.scalars(_intents(row).with_only_columns(Audit.action)))
    return [a for a in state.actions if a != issued and 'industry.aircraft.' + a not in sent]


def _binding(provider, state):
    return digest([provider.key, state.device_id])


def _read_aircraft(db, provider, scope, previous):
    if provider is None:
        return None
    try:
        with db.begin_nested():
            raw = provider.read(db, scope)
        if raw is None:
            return None
        state = AircraftReading.model_validate(raw)
        if (state.scope != scope or len(set(state.actions)) != len(state.actions)
                or state.status.casefold() in {'offline', 'stale', 'unknown', 'disconnected', 'unavailable'}
                or (previous and (previous.data['binding'] != _binding(provider, state)
                                  or previous.data['request_id'] != str(state.last_request_id)))
                or (state.plan and state.plan.observation_seconds > state.plan.duration_seconds)
                or ('start' in state.actions and not state.plan)
                or (state.status == 'ended' and state.actions)):
            return None
        return state
    except Exception:
        # Never expose a provider error, cached flight state or credentials.
        return None


def _scope_for(row, p):
    return AircraftScope(workspace_id=row.workspace_id, app_id=row.app_id, release_id=row.release_id,
                         task_id=row.id, step_id=row.current_step_id, user_id=p.user_id)


def _ended_order(db, p, app, row, previous):
    # A successor must never inherit a live command channel. Only the pinned,
    # disabled gateway's matching terminal receipt may survive a duty change.
    from .industry_aircraft_gateway import SiteProvider
    provider = _provider(app, p, db)
    if (not previous or previous.data.get('step_id') != row.current_step_id
            or not isinstance(provider, SiteProvider) or provider.link.enabled):
        return None
    original = _scope_for(row, p).model_copy(update={'user_id':previous.actor_id})
    state = _read_aircraft(db, provider, original, previous)
    if state and state.status == 'ended' and not state.actions:
        return state
    return None


def dispatch_receipt(db, p, app, row, *, continue_field):
    if continue_field and app.get('execution') != 'agents':
        raise HTTPException(409, '当前应用不支持并行核查。')
    result = {'continue_field': True} if continue_field else {}
    previous = _last_aircraft_intent(db, row)
    if previous:
        state = (_read_aircraft(db, _provider(app, p, db), _scope_for(row, p), previous)
                 if previous.actor_id == p.user_id else _ended_order(db, p, app, row, previous))
        if previous.actor_id != p.user_id and not state:
            raise HTTPException(409, '请管理员核对原调度的结束回执。')
        if not state or state.status != 'ended':
            if not continue_field:
                raise HTTPException(409, '尚未确认飞行任务结束，请核实设备状态或先派人员核查。')
            # This flag belongs to the signed dispatch history, not to
            # subsequent worker output. Settlement is a separate audit fact.
            result['aircraft_pending'] = True
    return result


class _UnmatchedReceipt(HTTPException):
    def __init__(self):
        super().__init__(409, '调度记录与设备请求不一致，请管理员核对。')


def _open_receipt(db, row, entry):
    last = _last_aircraft_intent(db, row)
    if (not last or last.data.get('step_id') != entry['step_id'] or last.actor_id != entry['user_id']
            or not last.data.get('binding') or not last.data.get('request_id')):
        # A lost or inconsistent audit must block closure, not the entire
        # inbox or an ongoing field visit.
        raise _UnmatchedReceipt()
    check = db.scalar(select(Audit.id).where(
        Audit.workspace_id == row.workspace_id, Audit.object_id == row.id,
        Audit.action == 'industry.aircraft.reconciled', Audit.data['app_id'].astext == row.app_id,
        Audit.data['release_id'].astext == row.release_id, Audit.data['step_id'].astext == entry['step_id'],
        Audit.data['request_id'].astext == last.data['request_id'],
        Audit.data['binding'].astext == last.data['binding']))
    return None if check else last


def aircraft_review(db, p, app, row):
    entry = next((s for s in row.history if s.get('aircraft_pending')), None)
    if not entry:
        return None
    if (row.workspace_id, row.app_id, row.release_id) != (p.workspace_id, app['id'], app['release_id']):
        raise HTTPException(404, '当前应用没有这项任务。')
    try:
        pending = _open_receipt(db, row, entry) is not None
    except _UnmatchedReceipt as error:
        return dict(pending=True, can_reconcile=False, message=error.detail)
    return dict(pending=pending, can_reconcile=pending and p.role == 'admin',
                message=('飞行回执待核对，现场核查可继续。归档前请管理员核对设备回执。'
                         if pending else '设备回执已核对，飞行任务已结束。'))


def require_receipt(db, p, app, row):
    review = aircraft_review(db, p, app, row)
    if review and review['pending']:
        raise HTTPException(409, '飞行任务尚未核对，请管理员先核对设备回执。')


class ReconcileReceipt(Contract):
    """The browser cannot supply a device, request number or reported state."""


@router.post('/{app_id}/tasks/{task_id}/aircraft/reconcile')
def reconcile_aircraft(app_id: str, task_id: str, body: ReconcileReceipt, p: P, db: DB, response: Response):
    require(p, 'admin')
    response.headers['Cache-Control'] = 'no-store'
    # Reconciliation is an administrator recording a verified receipt. It
    # must still work when a departed employee can no longer sign a task.
    from .industry_handover import _scope
    _scope(db, p, app_id, lock=True)
    app = load_task_app(db, p, app_id, task_id)
    row = _one(db, app, p, task_id, lock=True)
    entry = next((s for s in row.history if s.get('aircraft_pending')), None)
    if not entry:
        raise HTTPException(409, '没有需要核对的设备回执。')
    previous = _open_receipt(db, row, entry)
    if not previous:
        return aircraft_review(db, p, app, row)
    # The provider scopes its records to the original dispatch signer, never
    # the current reviewer, field assignee or the admin performing the check.
    scope = AircraftScope(workspace_id=row.workspace_id, app_id=row.app_id, release_id=row.release_id,
                          task_id=row.id, step_id=entry['step_id'], user_id=entry['user_id'])
    state = _read_aircraft(db, _provider(app, p, db), scope, previous)
    if not state:
        raise HTTPException(503, '尚未收到匹配的设备回执，请核实设备服务后重试。')
    if state.status != 'ended':
        raise HTTPException(409, '尚未确认飞行结束，请在设备服务核实后重新核对。')
    audit(db, p, 'industry.aircraft.reconciled', row.id, dict(
        app_id=row.app_id, release_id=row.release_id, step_id=entry['step_id'],
        request_id=previous.data['request_id'], binding=previous.data['binding'], status='ended'))
    db.flush()
    result = aircraft_review(db, p, app, row)
    db.commit()
    return result


def _authorized_aircraft(db, p, app, row):
    from .industry_coordination import require_flight

    if row.status != 'in_progress':
        raise HTTPException(409, '请在调度步骤签收后办理。')
    if row.accepted_by != p.user_id or _current(app, row)[2]['user_id'] != p.user_id:
        raise HTTPException(403, '请由当前步骤的签收人操作。')
    try:
        require_flight(db, app, row)
    except HTTPException as error:
        raise HTTPException(error.status_code, '仅可在协同核查的调度步骤办理。') from None
    scope = _scope_for(row, p)
    provider = _provider(app, p, db)
    if provider is None or _find(db, p, app, row):
        return None, scope, None
    previous = _last_aircraft_intent(db, row)
    if previous and previous.actor_id != p.user_id:
        return None, scope, _ended_order(db, p, app, row, previous)
    state = _read_aircraft(db, provider, scope, previous)
    if previous and state and state.actions:
        state = state.model_copy(update={'actions': _remaining_actions(db, row, state)})
    return provider, scope, state


def _aircraft_view(state, version):
    if state is None:
        return dict(available=False, actions=[])
    excluded = {'source', 'device_id', 'scope', 'last_request_id'}
    excluded.update(k for k in ('route', 'route_token') if getattr(state, k) is None)
    return dict(available=True, version=version, **state.model_dump(mode='json', exclude=excluded))


@router.get('/{app_id}/tasks/{task_id}/aircraft')
def aircraft_status(app_id: str, task_id: str, p: P, db: DB, response: Response):
    response.headers['Cache-Control'] = 'no-store'
    app = load_task_app(db, p, app_id, task_id)
    row = _one(db, app, p, task_id)
    _, _, state = _authorized_aircraft(db, p, app, row)
    result = _aircraft_view(state, row.version)
    previous = _last_aircraft_intent(db, row)
    if app.get('execution') == 'agents' and previous and (not state or state.status != 'ended'):
        result.update(version=row.version, can_continue_field=True)
    from .industry_supplement import dispatch_advice
    suggestion = dispatch_advice(db, p, app, row, state,
                                 outstanding=state is None and previous is not None)
    if suggestion:
        result['version'] = row.version
        result['supplement'], result['refresh_seconds'] = suggestion
    return result


def _intent_signature(row, body):
    return digest({'aircraft_task': row.id, 'body': body.model_dump(mode='json', exclude_none=True)})


@router.post('/{app_id}/tasks/{task_id}/aircraft/check-request')
def check_aircraft_request(app_id: str, task_id: str, body: AircraftCommand, p: P, db: DB, response: Response):
    """Resolve an ambiguous HTTP response without ever calling a device provider.

    Both paths take the instance lock. If the check wins the race, reserve the
    missing request id with a distinct hash so a delayed POST cannot issue it.
    This is a registration receipt only, never proof of a completed flight.
    """
    response.headers['Cache-Control'] = 'no-store'
    app = load_task_app(db, p, app_id, task_id, for_write=True)
    row = _one(db, app, p, task_id, lock=True)
    key = str(body.request_id)
    signature = _intent_signature(row, body)
    closed = digest({'unregistered_aircraft_request': signature})
    receipt = db.scalar(select(IndustryTaskRequest).where(
        IndustryTaskRequest.workspace_id == p.workspace_id, IndustryTaskRequest.app_id == app_id,
        IndustryTaskRequest.request_id == key))
    if receipt:
        if (receipt.actor_id != p.user_id or receipt.task_id != task_id or
                receipt.request_hash not in (signature, closed)):
            raise HTTPException(409, '请求与登记记录不一致，请核对原任务。')
        return dict(recorded=receipt.request_hash == signature, version=row.version)
    if (app.get('coordination', {}).get(row.business_key, {}).get(body.step_id) != 'dispatch'
            or body.version > row.version):
        raise HTTPException(409, '请核对原调度步骤。')
    active = (row.status == 'in_progress' and body.step_id == row.current_step_id
              and row.accepted_by == p.user_id and _current(app, row)[2]['user_id'] == p.user_id)
    if not active and not any(item['step_id'] == body.step_id and item.get('user_id') == p.user_id
                              for item in row.history):
        raise HTTPException(403, '请由原调度签收人核对。')
    db.add(IndustryTaskRequest(workspace_id=p.workspace_id, app_id=app_id, task_id=row.id,
                               actor_id=p.user_id, request_id=key, request_hash=closed))
    audit(db, p, 'industry.aircraft.unregistered', row.id, dict(
        app_id=app_id, release_id=row.release_id, step_id=body.step_id, request_id=key, action=body.action))
    version = row.version
    db.commit()
    return dict(recorded=False, version=version)


@router.post('/{app_id}/tasks/{task_id}/aircraft')
def aircraft_intent(app_id: str, task_id: str, body: AircraftCommand, p: P, db: DB, response: Response):
    response.headers['Cache-Control'] = 'no-store'
    app = load_task_app(db, p, app_id, task_id, for_write=True)
    row = _one(db, app, p, task_id, lock=True)
    provider, scope, state = _authorized_aircraft(db, p, app, row)
    request_id = str(body.request_id)
    signature = _intent_signature(row, body)
    receipt = db.scalar(select(IndustryTaskRequest).where(
        IndustryTaskRequest.workspace_id == p.workspace_id,
        IndustryTaskRequest.app_id == app['id'], IndustryTaskRequest.request_id == request_id))
    if receipt:
        if receipt.actor_id != p.user_id or receipt.task_id != row.id or receipt.request_hash != signature:
            raise HTTPException(409, '此请求已用于其他操作，请刷新任务。')
        if not state:
            raise HTTPException(503, '请求已保存，当前无法读取设备状态，请稍后刷新。')
        return _aircraft_view(state, row.version)
    if (body.version, body.step_id) != (row.version, row.current_step_id):
        raise HTTPException(409, '任务进度已更新，请刷新后重试。')
    if not state:
        raise HTTPException(503, _UNAVAILABLE)
    if body.action not in state.actions:
        raise HTTPException(409, '设备状态已变化，请刷新后选择可用操作。')
    if body.action in ('plan', 'start') and state.route_token != body.route_token:
        raise HTTPException(409, '航线或飞行条件已变化，请更新状态后重新确认。')
    try:
        provider.record_intent(db, scope, body.action, request_id)
        db.flush()
    except Exception:
        raise HTTPException(503, _UNAVAILABLE) from None
    updated = _read_aircraft(db, provider, scope, None)
    if not updated or updated.device_id != state.device_id or updated.last_request_id != body.request_id:
        raise HTTPException(503, _UNAVAILABLE)
    row.version += 1
    db.add(IndustryTaskRequest(workspace_id=p.workspace_id, app_id=app['id'], task_id=row.id,
                               actor_id=p.user_id, request_id=request_id, request_hash=signature))
    audit(db, p, 'industry.aircraft.' + body.action, row.id,
          dict(app_id=row.app_id, release_id=row.release_id, step_id=row.current_step_id, version=row.version,
               request_id=request_id, binding=_binding(provider, updated)))
    result = _aircraft_view(updated, row.version)
    result['actions'] = _remaining_actions(db, row, updated, issued=body.action)
    db.commit()
    return result

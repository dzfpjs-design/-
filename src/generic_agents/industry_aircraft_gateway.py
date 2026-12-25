"""Durable inbox for a site-operated flight service, separate from OSD and simulations.

The trusted service initiates all communication. A web user cannot provide an
endpoint, submit a receipt, or use the platform as a vehicle controller.
"""
import hashlib
import hmac
import os
import re
import stat
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field, StrictBool, ValidationError
from starlette.concurrency import run_in_threadpool
from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, UniqueConstraint, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .contracts import Contract, digest
from . import fire_aircraft_pair as pairs
from .industry_air_route import Conditions, Corridor, evaluate, unavailable
from .industry_automation import settings_for
from .industry_camera import task_point
from .industry_flight import (AircraftPlan, AircraftReading, _PROVIDERS,
                              _last_aircraft_intent)
from .industry_incidents import is_smoke
from .industry_preview import _member_names, _validate_source, load_app
from .industry_task_models import IndustryTask
from .industry_tasks import _current
from .models import Base, DomainInstance, Membership, Row, Scoped, User, now
from .security import Principal
from .services import audit, require, scoped
from .setup_api import DB, P

router = APIRouter(prefix='/api')
_LIVE = timedelta(seconds=45)
_PICKUP = timedelta(seconds=30)
_ROUTE = timedelta(minutes=3)
_MANAGE = '/industry-apps/{app_id}/aircraft-gateway'


class IndustryAircraftLink(Row, Scoped, Base):
    __tablename__ = 'industry_aircraft_links'
    __table_args__ = (UniqueConstraint('workspace_id', 'app_id', 'release_id'),)
    app_id: Mapped[str] = mapped_column(ForeignKey('domain_instances.id'))
    release_id: Mapped[str] = mapped_column(ForeignKey('domain_instance_releases.id'))
    actor_id: Mapped[str] = mapped_column(ForeignKey('users.id'))
    enabled: Mapped[bool] = mapped_column(Boolean)
    revision: Mapped[int] = mapped_column(Integer)
    last_seen: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    data: Mapped[dict] = mapped_column(JSONB)


class IndustryAircraftOrder(Row, Scoped, Base):
    __tablename__ = 'industry_aircraft_orders'
    link_id: Mapped[str] = mapped_column(ForeignKey('industry_aircraft_links.id'), index=True)
    task_id: Mapped[str] = mapped_column(ForeignKey('industry_tasks.id'), unique=True)
    actor_id: Mapped[str] = mapped_column(ForeignKey('users.id'))
    step_id: Mapped[str] = mapped_column(String(256))
    request_id: Mapped[str] = mapped_column(String(36), unique=True)
    action: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(24))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    data: Mapped[dict] = mapped_column(JSONB)


class Service(Contract):
    service_id: UUID
    workspace_id: UUID
    app_id: UUID
    release_id: UUID
    device_id: str = Field(pattern=r'^[A-Za-z0-9_-]{1,64}$')
    name: str = Field(pattern=r'^[\u4e00-\u9fa5A-Za-z0-9 _-]{1,48}$')
    token_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    corridor: Corridor | None = None
    paired_images: StrictBool | None = None
    thermal_format: pairs.radiometry.ThermalFormat | None = None
    registration: pairs.alignment.Profile | None = None

    @property
    def pin(self):
        return digest(self.model_dump(mode='json', exclude={'name', 'token_sha256'}, exclude_none=True))


class Catalogue(Contract):
    version: Literal[1]
    services: list[Service] = Field(max_length=256)


class Authorization(Contract):
    service_id: UUID | None = None
    release_id: UUID
    revision: int = Field(strict=True, ge=0)
    request_id: UUID
    enabled: StrictBool


def _services():
    """Operator provisioned. Never load executable code or a user-provided URL."""
    path = os.environ.get('GA_AIRCRAFT_GATEWAYS_FILE', '')
    if not path or not os.path.isabs(path):
        return {}
    try:
        # Only the deployment owner and root can provision controllers.
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
            st = os.fstat(stream.fileno())
            if (not stat.S_ISREG(st.st_mode) or st.st_uid not in (0, os.geteuid())
                    or st.st_mode & 0o077 or st.st_size > 262144):
                return {}
            items = Catalogue.model_validate_json(stream.read(262145)).services
        for key in ('service_id', 'device_id', 'token_sha256'):
            if len({str(getattr(i, key)).casefold() for i in items}) != len(items):
                return {}
        return {str(i.service_id): i for i in items}
    except (OSError, ValueError, ValidationError):
        return {}


def _check(ok, message='服务或任务状态已变化，请重新核对。', status=409):
    if not ok:
        raise HTTPException(status, message)


def _options(p, app):
    return {k: item for k, item in _services().items() if
            (str(item.workspace_id), str(item.app_id), str(item.release_id)) ==
            (p.workspace_id, app['id'], app['release_id'])}


def _link(db, p, app):
    return db.scalar(select(IndustryAircraftLink).filter_by(
        workspace_id=p.workspace_id, app_id=app['id'], release_id=app['release_id']))


def _orders(link):
    return select(IndustryAircraftOrder).filter_by(workspace_id=link.workspace_id, link_id=link.id)


def _open(db, link):
    return db.execute(_orders(link).where(IndustryAircraftOrder.status != 'ended')).scalar_one_or_none()


def _admin(db, link):
    return db.scalar(select(User.id).join(Membership, Membership.user_id == User.id).where(
        User.id == link.actor_id, User.active.is_(True),
        Membership.workspace_id == link.workspace_id, Membership.role == 'admin'))


def _allowed(db, app, link, service):
    return bool(link.enabled and service and service.pin == link.data['pin']
                and digest(app['roles']) == link.data['roles'] and _admin(db, link)
                and settings_for(db, app, link.workspace_id).enabled)


def _recent(link):
    return link.last_seen and timedelta(0) <= now() - link.last_seen <= _LIVE


def _view(db, p, app):
    link = _link(db, p, app)
    matches = _options(p, app) if any(is_smoke(app, b['key']) for b in app['businesses']) else {}
    if (p.workspace_id, app['id'], app['release_id']) in _PROVIDERS:
        matches = {}
    selected = link.data['service'] if link else None
    enabled = bool(link and link.enabled)
    order = _open(db, link) if link else None
    pending = None
    if order:
        title = db.scalar(select(IndustryTask.title).filter_by(workspace_id=p.workspace_id,
            app_id=app['id'], release_id=app['release_id'], id=order.task_id))
        pending = dict(title=title or '飞行核查', action=order.action, status=order.status)
    if not enabled:
        status = 'waiting' if order else 'inactive'
        if order:
            matches = {}
    elif selected not in matches:
        status = 'unavailable'
    elif not _allowed(db, app, link, matches[selected]):
        status = 'invalid'
    else:
        status = 'active' if _recent(link) else 'offline'
    route = None
    if status in ('active', 'offline') and (network := matches[selected].corridor):
        current = _conditions(link)
        route = dict(home=network.home, stops=len(network.stops), legs=len(network.legs),
                     valid_until=network.valid_until, measured_at=current.measured_at if current else None,
                     reason='航线授权已过期。' if network.valid_until <= now() else
                     ('飞行中' if current and current.state == 'airborne' else unavailable(current)))
    return dict(enabled=enabled, revision=link.revision if link else 0, status=status, selected=selected,
                **({'route': route} if route else {}),
                label=link.data['name'] if link else None, last_seen=link.last_seen if link else None,
                pending=pending, version=app['release_number'], release_id=app['release_id'],
                options=[dict(id=k, name=item.name) for k, item in matches.items()])


@router.get(_MANAGE)
def read_aircraft_link(app_id: str, p: P, db: DB):
    require(p, 'admin')
    return _view(db, p, load_app(db, p, app_id))


@router.post(_MANAGE)
def authorize_aircraft(app_id: str, body: Authorization, p: P, db: DB):
    require(p, 'admin')
    scoped(db, DomainInstance, app_id, p, True)
    app = load_app(db, p, app_id, for_write=body.enabled)
    _check(app.get('execution') == 'agents' and str(body.release_id) == app['release_id'])
    if not body.enabled:
        _member_names(db, p, set(), lock=True)
    link = _link(db, p, app)
    signature = digest(body.model_dump(mode='json'))
    if link and link.data['request'] == str(body.request_id):
        _check(link.actor_id == p.user_id and link.data['signature'] == signature)
        return _view(db, p, app)
    _check((link.revision if link else 0) == body.revision)
    if body.enabled:
        _check(any(is_smoke(app, b['key']) for b in app['businesses'])
               and (p.workspace_id, app_id, app['release_id']) not in _PROVIDERS)
        _check(not link or (not link.enabled and not _open(db, link)), '请先核对在途任务并停用原服务。')
        service = _options(p, app).get(str(body.service_id))
        _check(service and settings_for(db, app, p.workspace_id).enabled,
               '请核对当前版本的服务授权和自动办理开关。')
        if not link:
            link = IndustryAircraftLink(workspace_id=p.workspace_id, app_id=app_id, release_id=app['release_id'])
            db.add(link)
        elif link.data['pin'] != service.pin:
            from .industry_flight import ensure_can_publish
            ensure_can_publish(db, p, app)
        link.data = dict(service=str(service.service_id), pin=service.pin, name=service.name,
                         device=service.device_id, roles=digest(app['roles']))
        link.last_seen = None
    else:
        _check(link and link.enabled and not body.service_id)
    link.data = dict(link.data, request=str(body.request_id), signature=signature)
    link.actor_id, link.enabled, link.revision = p.user_id, body.enabled, body.revision + 1
    audit(db, p, 'industry.aircraft.permission', app_id, dict(release_id=app['release_id'],
          enabled=body.enabled, pin=link.data['pin'], revision=link.revision))
    db.flush()
    result = _view(db, p, app)
    db.commit()
    return result

_STATES = {
    'cancelled': ('已超时或授权发生变化，请核对设备回执。', []),
    'queued': ('请求已登记，等待飞行服务领取。', []),
    'claimed': ('请求已领取，等待设备回执。', []),
    'planned': ('航线已核对，请确认起飞或结束任务。', ['start', 'finish']),
    'flying': ('设备已回报起飞，请核对现场和返航条件。', ['return']),
    'landed': ('已降落，请核对后结束任务。', ['finish']),
    'ended': ('设备端已确认任务结束。', []),
}
_OBSERVATIONS = {'alarm': '发现异常，请核实现场。', 'clear': '无人机回报未见异常，仍需现场核实。', 'unknown': '暂时无法判断。'}


def _observation_text(order):
    if order:
        observation = order.data.get('flight_observation') or {}
        if observation.get('prior_alarm'):
            return '飞行中曾报告异常，请核对飞行记录并核实现场。'
        return _OBSERVATIONS.get(observation.get('finding', order.data.get('finding')))


def _valid_plan(order):
    stamp = order.data.get('planned_at')
    return stamp and timedelta(0) <= now() - datetime.fromisoformat(stamp) < _ROUTE


def _conditions(link):
    if data := link.data.get('conditions'):
        current = Conditions.model_validate(data)
        if timedelta(0) <= now() - current.measured_at <= _LIVE:
            return current
    return None


def _route(db, link, service, task_id):
    row = db.scalar(select(IndustryTask).filter_by(workspace_id=link.workspace_id, app_id=link.app_id,
        release_id=link.release_id, id=task_id))
    return evaluate(service.corridor, _conditions(link), task_point(db, link, row), now())


def _return_check(c, request_id):
    if not c or c.state == 'link_lost':
        return '飞行连接中断，请联系机组核对位置和返航状态。'
    if (not c.return_authorized or str(c.request_id) != request_id
            or c.state not in ('airborne', 'low_battery')):
        return '返航条件待确认，请联系机组核实。'
    return ''


def _route_state(db, link, service, task_id, order, status, message, actions):
    """A recommendation is not a flight clearance. Do not infer landing from telemetry."""
    c = _conditions(link)
    details = dict(battery_pct=c.battery_pct, measured_at=c.measured_at.isoformat()) if c else {}
    token = None
    if order and status in ('queued', 'claimed', 'flying') and order.action in ('start', 'return'):
        details.update(order.data.get('itinerary', {}))
    if status in ('ready', 'planned'):
        route = _route(db, link, service, task_id)
        reason = route.get('reason')
        if not reason and order and order.data['route_digest'] != route['route_digest']:
            reason = '现场位置或可用航段已变化，请结束原航线。'
        if reason:
            message = reason + ' 可先安排人员核查。'
            details['alert'] = True
            actions = ['finish'] if order and _recent(link) else []
        elif status == 'ready' or 'start' in actions:
            details.update(route['view'])
            message = '可到达观测点，建议无人机与人员同步核查。' if status == 'ready' else message
            token = digest([task_id, link.data['pin'], route['route_digest'], c.battery_pct,
                            c.reserve_seconds, c.remaining_seconds])
    elif status == 'flying':
        reason = _return_check(c, order.request_id)
        low = c and c.state == 'low_battery'
        if low or reason:
            details['alert'] = True
            message = ('电量不足。' if low else '') + (reason or '设备已确认可返航，请及时核对。')
        if reason:
            actions = []
    elif status in ('queued', 'claimed') and order.action in ('plan', 'start') and c and unavailable(c):
        details['alert'] = True
        message = unavailable(c) + ' 请核实设备回执，勿重复派发。'
    elif status in ('queued', 'claimed') and (not c or c.state == 'link_lost'):
        details['alert'] = True
        message = '飞行状态中断，请联系机组核对回执，勿重复派发。'
    if not _recent(link):
        actions = []
    return dict(route=details, route_token=token, message=message, actions=actions)


def _flight_allowed(db, link, service, order):
    if not service.corridor:
        return True
    if order.action == 'return':
        return not _return_check(_conditions(link), order.data['airborne_request'])
    if order.action in ('plan', 'start'):
        route = _route(db, link, service, order.task_id)
        return not route.get('reason') and order.data['route_digest'] == route['route_digest']
    return True


class SiteProvider:
    """Only persist intents here. The gateway cannot perform network I/O on this path."""
    def __init__(self, app, link, service):
        self.app, self.link, self.service = app, link, service
        self.key = 'site-aircraft:' + link.data['pin']

    def read(self, db, scope):
        link = self.link
        if (scope.workspace_id, scope.app_id, scope.release_id) != (link.workspace_id, link.app_id, link.release_id):
            return None
        order = db.scalar(_orders(link).filter_by(task_id=scope.task_id))
        if order and (order.actor_id != scope.user_id or order.step_id != scope.step_id
                      or order.data['pin'] != link.data['pin']):
            return None
        if not order or order.status != 'ended':
            if (not _allowed(db, self.app, link, self.service)
                    or (not self.service.corridor and not _recent(link))):
                return None
        if not order:
            if _open(db, link):
                return None
            status, message, actions = 'ready', '可提交规划请求，等待设备端核对飞行条件。', ['plan']
        else:
            status = order.status
            message, actions = _STATES[status]
            if status == 'planned' and not _valid_plan(order):
                message, actions = '航线已过期，请结束任务并安排现场核查。', ['finish']
            if status == 'queued' and now() - order.updated_at >= _PICKUP:
                message = '已超过领取时限，请在设备端核对，勿重复派发。'
        info = dict(message=message, actions=actions)
        if self.service and self.service.corridor and status != 'ended':
            info = _route_state(db, link, self.service, scope.task_id, order, status, message, actions)
        return AircraftReading(source='equipment', scope=scope, device_id=link.data['device'],
            device_name=link.data['name'], last_request_id=order.request_id if order else None,
            status=status, **info,
            plan=order.data.get('plan') if order else None,
            observation=_observation_text(order))

    def record_intent(self, db, scope, action, request_id):
        state = self.read(db, scope)
        _check(state and action in state.actions)
        revision = settings_for(db, self.app, scope.workspace_id).revision
        route = (_route(db, self.link, self.service, scope.task_id)
                 if self.service.corridor and action == 'plan' else None)
        order = db.scalar(_orders(self.link).filter_by(task_id=scope.task_id))
        if not order:
            order = IndustryAircraftOrder(workspace_id=scope.workspace_id, link_id=self.link.id,
                task_id=scope.task_id, step_id=scope.step_id, actor_id=scope.user_id,
                data={'pin': self.link.data['pin'], 'receipts': []})
            db.add(order)
        order.data = dict(order.data, automation=revision)
        if route:
            itinerary = {k: v for k, v in route['view'].items()
                         if k not in ('margin_seconds', 'reserve_seconds')}
            order.data = dict(order.data, route_digest=route['route_digest'],
                              manifest=route['manifest'], itinerary=itinerary)
        if self.service.corridor and action == 'return':
            order.data = dict(order.data, airborne_request=order.request_id)
        order.action, order.request_id, order.status = action, request_id, 'queued'
        order.updated_at = now()


def durable_provider(db, p, app):
    if app.get('execution') == 'agents':
        link = _link(db, p, app)
        if link:
            return SiteProvider(app, link, _options(p, app).get(link.data['service']))
    return None


def _identity(request, service_id):
    # No browser cookies or ambient user authorization. A distinct high-entropy
    # key per gateway is required even when the API is on a loopback interface.
    local = (request.client and request.client.host in {'127.0.0.1', '::1'}
             and request.url.hostname in {'127.0.0.1', '::1', 'localhost'})
    token = request.headers.get('authorization', '')
    service = _services().get(str(service_id))
    _check((request.url.scheme == 'https' or local) and service and 'origin' not in request.headers
           and 'cookie' not in request.headers and re.fullmatch(r'Bearer [A-Za-z0-9_-]{43,128}', token)
           and hmac.compare_digest(hashlib.sha256(token[7:].encode()).hexdigest(), service.token_sha256),
           '飞行服务身份未通过核验。', 401)
    return service


def _authenticate(db, request, service_id):
    service = _identity(request, service_id)
    workspace, app_id, release = str(service.workspace_id), str(service.app_id), str(service.release_id)
    instance = db.scalar(select(DomainInstance).filter_by(workspace_id=workspace, id=app_id)
                         .with_for_update().execution_options(populate_existing=True))
    _check(instance and instance.active_release_id == release, '应用版本不再接收请求。', 403)
    link = db.scalar(select(IndustryAircraftLink).filter_by(workspace_id=workspace, app_id=app_id,
                     release_id=release).with_for_update())
    _check(link and link.data['pin'] == service.pin, '当前应用未授权此服务。', 403)
    return link, service


def _target(db, link, order):
    row = db.scalar(select(IndustryTask).filter_by(workspace_id=link.workspace_id, id=order.task_id,
        app_id=link.app_id, release_id=link.release_id).with_for_update())
    _check(row and link.data['pin'] == order.data['pin'])
    last = _last_aircraft_intent(db, row)
    _check(last and last.actor_id == order.actor_id and last.data['step_id'] == order.step_id
           and last.action == 'industry.aircraft.' + order.action
           and last.data['request_id'] == order.request_id
           and last.data['binding'] == digest(['site-aircraft:' + link.data['pin'], link.data['device']]))
    return row


def _can_deliver(db, link, service, order, row):
    if (not link.enabled or not _recent(link) or not _admin(db, link) or row.status != 'in_progress'
            or row.current_step_id != order.step_id or row.accepted_by != order.actor_id
            or not timedelta(0) <= now() - order.updated_at < _PICKUP
            or order.action == 'start' and not _valid_plan(order)):
        return False
    p = Principal(link.actor_id, link.workspace_id, 'admin', '')
    try:
        app = load_app(db, p, link.app_id)
        _validate_source(db, p, app['source'])
        members = _member_names(db, p, {r['user_id'] for r in app['roles'].values()}, lock=False, worker=True)
        return (_allowed(db, app, link, service)
                and _flight_allowed(db, link, service, order)
                and order.data['automation'] == settings_for(db, app, link.workspace_id).revision
                and all(members[r['user_id']] == r['username'] for r in app['roles'].values())
                and _current(app, row)[2]['user_id'] == order.actor_id
                and app['coordination'][row.business_key].get(order.step_id) == 'dispatch')
    except HTTPException:
        return False


def _event(db, link, order, event, *, proof=None):
    owner = Principal(link.actor_id, link.workspace_id, 'admin', '')
    audit(db, owner, 'industry.gateway.' + event, order.task_id, dict(
        service=link.data['pin'], request_id=order.request_id, action=order.action,
        status=order.status, release_id=link.release_id, state=digest(order.data),
        evidence_digest=order.data.get('evidence_digest') if event == 'receipt' else proof))


@router.post('/industry-aircraft/{service_id}/receive')
def receive(service_id: UUID, request: Request, db: DB):
    link, service = _authenticate(db, request, service_id)
    order = _open(db, link)
    if not order:
        _check(link.enabled, '服务已停用。', 403)
        result = {'kind': 'idle'}
    else:
        row = _target(db, link, order)
        # Never send the original action on a second poll, after a handoff,
        # after expiry, or while waiting for a lost receipt.
        result = dict(kind='reconcile', request_id=order.request_id, task_id=order.task_id,
                      device_id=service.device_id)
        if order.status == 'queued':
            if _can_deliver(db, link, service, order, row):
                order.status = 'claimed'
                expires = order.updated_at + _PICKUP
                if order.action == 'start':
                    expires = min(expires, datetime.fromisoformat(order.data['planned_at']) + _ROUTE)
                if service.corridor and order.action in ('plan', 'start', 'return'):
                    expires = min(expires, Conditions.model_validate(link.data['conditions']).measured_at + _LIVE)
                    if order.action != 'return':
                        result['route'] = order.data['manifest']
                        duration = timedelta(seconds=order.data['manifest']['plan']['duration_seconds'])
                        expires = min(expires, service.corridor.valid_until - duration)
                result.update(kind='command', action=order.action, subject=row.subject,
                              route_digest=order.data.get('route_digest'),
                              expires_at=expires.isoformat())
            else:
                order.status = 'cancelled'
            _event(db, link, order, order.status)
    if service.corridor:
        result['authorization_revision'] = link.revision
        if order:
            result['route_digest'] = order.data.get('route_digest')
    link.last_seen = now()
    db.commit()
    return result


class ServiceReceipt(Contract):
    request_id: UUID
    task_id: UUID
    device_id: str = Field(pattern=r'^[A-Za-z0-9_-]{1,64}$')
    status: Literal['planned', 'flying', 'landed', 'ended']
    route_digest: str | None = Field(default=None, pattern=r'^[a-f0-9]{64}$')
    plan: AircraftPlan | None = None
    finding: Literal['alarm', 'clear', 'unknown'] | None = None
    evidence_digest: str = Field(pattern=r'^[a-f0-9]{64}$')
    grounded: StrictBool = False


@router.post('/industry-aircraft/{service_id}/receipt')
def receipt(service_id: UUID, body: ServiceReceipt, request: Request, db: DB):
    link, service = _authenticate(db, request, service_id)
    order = db.scalar(_orders(link).filter_by(task_id=str(body.task_id)).with_for_update())
    _check(order and body.device_id == service.device_id and order.data['pin'] == service.pin)
    signature = digest(body.model_dump(mode='json'))
    if signature in order.data['receipts']:
        return {'saved': True}
    _check(order.request_id == str(body.request_id))
    row = _target(db, link, order)
    data = dict(order.data)
    _check(body.grounded == (body.status in {'landed', 'ended'}))
    _check(body.finding is None or body.status in {'flying', 'landed'})
    if body.status == 'planned':
        _check(order.status == 'claimed' and order.action == 'plan' and body.plan and body.route_digest
               and body.plan.duration_seconds >= body.plan.observation_seconds
               and _can_deliver(db, link, service, order, row))
        if service.corridor:
            _check(body.route_digest == data['route_digest']
                   and body.plan.model_dump(mode='json') == data['manifest']['plan'],
                   '回执与核准航线不一致。')
        data.update(plan=body.plan.model_dump(mode='json'), planned_at=now().isoformat(),
                    route_digest=body.route_digest)
    else:
        _check(body.plan is None and body.route_digest == data.get('route_digest'))
        if body.status == 'flying':
            _check(order.status == 'claimed' and order.action == 'start'
                   and _can_deliver(db, link, service, order, row))
            data['airborne_at'] = now().isoformat()
            data['airborne_automation'] = data['automation']
        elif body.status == 'landed':
            _check(order.status == 'flying' or
                   (order.status == 'claimed' and order.action in {'start', 'return'}))
        else:
            # Revocation closes the command channel, but a still-authenticated
            # device can confirm a safe terminal state for this pinned request.
            _check(order.status in {'claimed', 'cancelled', 'planned', 'flying', 'landed'})
    if body.finding:
        previous = data.get('flight_observation', {})
        data['finding'] = body.finding
        data['flight_observation'] = dict(finding=body.finding, phase=body.status, at=now().isoformat(),
            route=data.get('route_digest'), receipt=signature, revision=link.revision)
        # Images are optional. Keep the earlier signed alarm for this order
        # and route, without transferring its pictures to the landing report.
        if (body.status == 'landed' and body.finding != 'alarm'
                and previous.get('finding') == 'alarm' and previous.get('revision') == link.revision
                and previous.get('route') == body.route_digest and previous.get('receipt') in data['receipts']):
            data['flight_observation'].update(prior_alarm=True, prior_receipt=previous['receipt'],
                                              prior_at=previous['at'])
    data.update(evidence_digest=body.evidence_digest, receipts=[*data['receipts'], signature])
    order.data, order.status = data, body.status
    link.last_seen = now()
    _event(db, link, order, 'receipt')
    db.commit()
    return {'saved': True}


class AirborneObservation(Contract):
    status: Literal['observed']
    task_id: UUID
    request_id: UUID
    device_id: str = Field(pattern=r'^[A-Za-z0-9_-]{1,64}$')
    route_digest: str = Field(pattern=r'^[a-f0-9]{64}$')
    finding: Literal['alarm', 'clear', 'unknown']
    evidence_digest: str = Field(pattern=r'^[a-f0-9]{64}$')


class FlightUpload(Contract):
    receipt: ServiceReceipt | AirborneObservation = Field(discriminator='status')
    images: pairs.Images


def _initial_report_can_yield(observation, body, receipts, revision, *, order=None):
    # The takeoff acknowledgement may precede the first view of the incident.
    # Only an explicit alarm can replace its non-alarm, never an existing pair.
    if not (body.finding == 'alarm' and observation.get('finding') in ('clear', 'unknown')
            and not observation.get('prior_alarm') and 'images' not in observation
            and observation.get('revision') == revision and observation.get('route') == body.route_digest
            and observation.get('receipt') in receipts):
        return False
    if 'phase' in observation:
        return observation['phase'] == 'flying'
    # Older orders did not store the phase. Require an exact reconstruction of
    # the last accepted takeoff receipt, including its original evidence digest.
    if (not order or order.action != 'start' or order.status != 'flying'
            or receipts[-1] != observation['receipt'] or order.data.get('finding') != observation['finding']):
        return False
    try:
        takeoff = ServiceReceipt(request_id=order.request_id, task_id=order.task_id, device_id=body.device_id,
                                 status='flying', route_digest=order.data.get('route_digest'),
                                 finding=observation['finding'], evidence_digest=order.data.get('evidence_digest'))
    except ValidationError:
        return False
    return digest(takeoff.model_dump(mode='json')) == observation['receipt']


def _save_images(db, request, service_id, content):
    try:
        upload = FlightUpload.model_validate_json(content)
    except ValidationError:
        raise HTTPException(422, '请核对飞行回执和两张画面。') from None
    body = upload.receipt
    _check(body.status == 'observed' or
           (body.status == 'landed' and body.grounded and body.finding and body.route_digest))
    decoded = upload.images.decode()
    _check(body.evidence_digest == pairs.evidence_digest(body, decoded[2]), '画面与回执不一致。')
    # Authenticate again after reading the body. Hold no DB locks during upload.
    link, service = _authenticate(db, request, service_id)
    owner = Principal(link.actor_id, link.workspace_id, 'admin', '')
    app = load_app(db, owner, link.app_id)
    _check(service.paired_images and service.corridor and _allowed(db, app, link, service),
           '当前服务未获画面回传授权。', 403)
    _check(not upload.images.thermal_format or service.thermal_format == upload.images.thermal_format,
           '当前服务未获测温数据回传授权。', 403)
    if upload.images.registration:
        _check(service.registration is not None, '当前服务未配置双光标定。', 403)
        _check(pairs.registration(service.registration, decoded[2]) is not None,
               '双光标定、拍摄时差、距离或画面尺寸不匹配。', 422)
    order = db.scalar(_orders(link).filter_by(task_id=str(body.task_id)).with_for_update())
    _check(order and order.data['pin'] == service.pin and body.device_id == service.device_id
           and order.data.get('airborne_automation') == settings_for(db, app, link.workspace_id).revision)
    signature = digest(body.model_dump(mode='json'))
    observation = order.data.get('flight_observation')
    first = body.status == 'observed' and (not observation or _initial_report_can_yield(
        observation, body, order.data['receipts'], link.revision, order=order))
    if first:
        _check(order.status == 'flying' and order.action == 'start'
               and str(body.request_id) == order.request_id and body.route_digest == order.data.get('route_digest'))
    else:
        _check(observation and observation['revision'] == link.revision
               and observation['receipt'] == signature and signature in order.data['receipts'])
    row = db.scalar(select(IndustryTask).filter_by(workspace_id=link.workspace_id, id=order.task_id,
        app_id=link.app_id, release_id=link.release_id).with_for_update())
    from .industry_fire import response_flow
    _check(row and row.status != 'completed' and is_smoke(app, row.business_key) and response_flow(app))
    point = task_point(db, owner, row)
    _check(point and order.data.get('manifest') and
           digest([point, order.data['manifest']]) == body.route_digest, '请核对本次航线与事件位置。')
    if first:
        # Only the observation changes. This is not a command acknowledgement
        # and cannot advance the flight state or refresh the safety heartbeat.
        observation = dict(finding=body.finding, phase=body.status, at=now().isoformat(), route=body.route_digest,
                           receipt=signature, revision=link.revision)
        order.data = dict(order.data, flight_observation=observation, finding=body.finding,
                          receipts=[*order.data['receipts'], signature])
    if pairs.save(db, order, signature, decoded, receipt=body):
        _event(db, link, order, 'flight_images', proof=body.evidence_digest)
        db.commit()
    return {'saved': True}


@router.post('/industry-aircraft/{service_id}/flight-images')
async def flight_images(service_id: UUID, request: Request, db: DB):
    # A failed image upload must never block a landing receipt or a safe return.
    service = await run_in_threadpool(_identity, request, service_id)
    _check(service.paired_images and service.corridor, '当前服务未获画面回传授权。', 403)
    if request.headers.get('content-type', '').split(';')[0].strip().lower() != 'application/json':
        raise HTTPException(415, '请使用 JSON 提交画面。')
    content = bytearray()
    async for chunk in request.stream():
        if len(content) + len(chunk) > pairs.MAX_BODY:
            raise HTTPException(413, '回传画面过大。')
        content.extend(chunk)
    return await run_in_threadpool(_save_images, db, request, service_id, content)


@router.post('/industry-aircraft/{service_id}/conditions')
def conditions(service_id: UUID, body: Conditions, request: Request, db: DB):
    """Only a bound controller can report readiness. Polling never refreshes this clock."""
    link, service = _authenticate(db, request, service_id)
    owner = Principal(link.actor_id, link.workspace_id, 'admin', '')
    app = load_app(db, owner, link.app_id)
    _check(_allowed(db, app, link, service) and service.corridor
           and body.authorization_revision == link.revision and body.device_id == service.device_id
           and body.approval == service.corridor.approval, '当前设备或航线未获授权。', 403)
    _check(timedelta(0) <= now() - body.measured_at < _LIVE, '飞行条件已过期，请重新采集。')
    _check(set(body.blocked_legs) <= {leg.code for leg in service.corridor.legs},
           '航段不属于当前服务。')
    data = body.model_dump(mode='json')
    previous = link.data.get('conditions')
    if previous == data:
        return {'saved': True}
    if previous:
        _check(body.measured_at > Conditions.model_validate(previous).measured_at,
               '已收到更新的飞行条件。')
    link.last_seen = now()
    link.data = dict(link.data, conditions=data)
    order = _open(db, link)
    if order and order.status == 'queued' and not _flight_allowed(db, link, service, order):
        # A later "ready" update may not silently re-arm this pending command.
        order.status = 'cancelled'
        _event(db, link, order, 'cancelled')
    keys = ('state', 'weather_clear', 'airspace_clear', 'blocked_legs', 'return_authorized')
    if not previous or any(previous[k] != data[k] for k in keys):
        audit(db, owner, 'industry.gateway.conditions', order.task_id if order else link.app_id,
              dict(service=service.pin, revision=link.revision, state=body.state, evidence_digest=digest(data)))
    db.commit()
    return {'saved': True}

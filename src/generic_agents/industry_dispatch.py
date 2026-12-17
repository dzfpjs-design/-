"""Human scheduling of checked equipment. No device commands or external messages."""
from datetime import datetime, timedelta
import unicodedata
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import Field
from sqlalchemy import ForeignKey, Index, String, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .contracts import Contract, digest
from .industry_preview import _member_names, load_app, load_task_app
from .industry_sheets import (IndustrySheet, _PRODUCTION, _booking_code, _equipment_number,
                              _form, _unresolved, submitted)
from .industry_task_models import IndustryTask, IndustryTaskRequest
from .industry_tasks import _current, _one
from .models import Base, DomainInstance, Membership, Row, Scoped, User, now
from .services import audit, scoped
from .setup_api import DB, P


router = APIRouter(prefix='/api/industry-apps/{app_id}')
_ZONE = ZoneInfo('Asia/Shanghai')
_EMERGENCY = {'response', 'smoke'}
_STRICT_TIME = r'^\d{4}-\d\d-\d\dT\d\d:\d\d$'


class IndustryDispatch(Row, Scoped, Base):
    """A coordination record is separate from a signed plan and original issue."""
    __tablename__ = 'industry_dispatches'
    __table_args__ = (Index('ix_dispatch_scope', 'workspace_id', 'app_id', 'state'),)
    app_id: Mapped[str] = mapped_column(ForeignKey('domain_instances.id'))
    task_id: Mapped[str] = mapped_column(ForeignKey('industry_tasks.id'))
    actor_id: Mapped[str] = mapped_column(ForeignKey('users.id'))
    state: Mapped[str] = mapped_column(String(20))
    equipment_id: Mapped[str] = mapped_column(String(100))
    crew: Mapped[str] = mapped_column(String(100))
    start_at: Mapped[str] = mapped_column(String(16))
    end_at: Mapped[str] = mapped_column(String(16))
    data: Mapped[dict] = mapped_column(JSONB)


class DispatchCommand(Contract):
    action: Literal['reserve', 'request', 'approve', 'decline', 'withdraw', 'release', 'ack']
    request_id: UUID
    dispatch_id: UUID | None = None
    expected_state: str | None = Field(default=None, max_length=20)
    equipment_id: str = Field(default='', max_length=100)
    crew: str = Field(default='', max_length=100)
    start_at: str | None = Field(default=None, pattern=_STRICT_TIME)
    end_at: str | None = Field(default=None, pattern=_STRICT_TIME)
    reason: str = Field(default='', max_length=300, pattern=r'^[^\x00]*$')
    plan: str = Field(default='', max_length=64)


def _local():
    return now().astimezone(_ZONE).replace(tzinfo=None, second=0, microsecond=0)


def _period(start, end):
    try:
        first, last = datetime.fromisoformat(start or ''), datetime.fromisoformat(end or '')
    except ValueError:
        raise HTTPException(422, '请填写正确的起止时间。') from None
    if first >= last or last <= _local():
        raise HTTPException(422, '结束时间须晚于开始时间和当前时间。')


def _key(name):
    return _equipment_number(name).casefold()


def _records(row):
    return select(IndustryDispatch).where(IndustryDispatch.workspace_id == row.workspace_id,
                                          IndustryDispatch.app_id == row.app_id)


def _overlap(allocation, start, end):
    # Once overdue, a reservation is not silently released without a hand-back.
    return allocation.start_at < end and (allocation.end_at > start or
                                          allocation.end_at <= _local().isoformat(timespec='minutes'))


def check_booking(db, row, data):
    start, end = data.get('start_at'), data.get('end_at')
    if not start or not end or data.get('movement') == '未出库':
        return
    for record in db.scalars(_records(row).filter_by(state='reserved')):
        if _overlap(record, start, end):
            if data.get('equipment_id') and _key(data['equipment_id']) == _key(record.equipment_id):
                raise HTTPException(422, '该机具已安排应急核查，请更换机具或调整时段。')
            if data.get('operator_name') and _crew_key(data['operator_name']) == _crew_key(record.crew):
                raise HTTPException(422, '该人员或班组已有应急安排，请更换人员或调整时段。')


def _visible(db, p, app, row, versions):
    rid = row.release_id
    if rid not in versions:
        try:
            versions[rid] = load_app(db, p, app['id'], release_id=rid)
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
            versions[rid] = None
    return versions[rid]


def _crew_key(name):
    return unicodedata.normalize('NFKC', name or '').strip().casefold()


def _occupied(task, slot, code, facts, start, end):
    # Manual work may have a signed time window but no machine index.
    begin = slot.start_at or facts.get('start_at')
    finish = slot.end_at or facts.get('end_at')
    if task.status == 'completed' or facts.get('movement') == '未出库' or not begin or not finish:
        return None
    free = facts.get('returned_at') or finish
    issued = code == 'equipment' and not facts.get('returned_at')
    if begin >= end or (free <= start and not (issued and free <= _local().isoformat(timespec='minutes'))):
        return None
    return begin, free, issued


def check_crew_booking(db, app, row, data, shared=None):
    start, end = data.get('start_at'), data.get('end_at')
    crew = _crew_key(data.get('operator_name'))
    if not crew or not start or not end or data.get('movement') == '未出库':
        return
    # The release can change while a crew is still assigned. Match only signed
    # work, serialized by the same application lock as the machine booking.
    codes = {}
    records = db.execute(select(IndustryTask, IndustrySheet).join(
        IndustrySheet, IndustrySheet.task_id == IndustryTask.id).where(
        IndustrySheet.workspace_id == row.workspace_id, IndustrySheet.app_id == row.app_id,
        IndustryTask.workspace_id == row.workspace_id, IndustryTask.app_id == row.app_id,
        IndustryTask.status != 'completed', IndustryTask.id != row.id,
        IndustryTask.history[2]['answers']['operator_name'].astext.is_not(None)))
    for task, slot in records:
        if task.id == shared:
            continue
        facts = submitted(task)
        if _crew_key(facts.get('operator_name')) != crew:
            continue
        code = _booking_code(db, app, task, codes)
        if code in _PRODUCTION | {'equipment'} and _occupied(task, slot, code, facts, start, end):
            title = task.title if task.release_id == row.release_id else '其他版本的作业'
            raise HTTPException(422, f'该时段人员或班组已安排给“{title}”，请更换人员或调整时段。')


def _inventory(db, p, app, row, start, end):
    """Derive availability from signed forms, not the latest draft or a label."""
    versions, codes = {app['release_id']: app}, {}
    machines, checks, busy = {}, {}, []
    records = db.execute(select(IndustryTask, IndustrySheet).join(
        IndustrySheet, IndustrySheet.task_id == IndustryTask.id).where(
        IndustrySheet.workspace_id == p.workspace_id, IndustrySheet.app_id == row.app_id,
        IndustryTask.workspace_id == p.workspace_id, IndustryTask.app_id == row.app_id,
        (IndustrySheet.equipment_id.is_not(None) |
         IndustryTask.history[0]['answers']['equipment_id'].astext.is_not(None) |
         IndustryTask.history[2]['answers']['operator_name'].astext.is_not(None))))
    for task, slot in records:
        code = _booking_code(db, app, task, codes)
        if code not in _PRODUCTION | {'equipment'}:
            continue
        facts = submitted(task)
        visible = _visible(db, p, app, task, versions)
        try:
            number = _key(facts['equipment_id']) if facts.get('equipment_id') else ''
        except HTTPException:  # Do not let a malformed historical number block all other work.
            number = ''
        if number:
            checks.setdefault(number, []).append((task, slot, code, facts))
        if number and visible:
            item = machines.setdefault(number, dict(equipment_id=_equipment_number(facts['equipment_id'])))
            if code == 'equipment' and len(task.history) >= 2:
                timestamp = task.history[-1]['completed_at']
                if timestamp > item.get('checked_at', ''):
                    good = (facts.get('result') in ('正常入库', '维保复验合格') or
                            facts.get('availability') == '可用' and not facts.get('result'))
                    item.update(store=facts.get('store'), capability=facts.get('capability'),
                                checked_at=timestamp, checked=good, check_id=task.id)
        window = _occupied(task, slot, code, facts, start, end)
        if not window:
            continue
        begin, free, issued = window
        adjustable = bool(visible and code in _PRODUCTION and len(task.history) == 3 and
                          begin > _local().isoformat(timespec='minutes'))
        busy.append(dict(task_id=task.id, number=number, title=task.title if visible else '',
                         crew=facts.get('operator_name', ''), start_at=begin, end_at=free,
                         adjustable=adjustable, version=task.version, issued=issued))
    for record in db.scalars(_records(row).filter_by(state='reserved')):
        if not _overlap(record, start, end):
            continue
        owner = db.get(IndustryTask, record.task_id)
        visible = (owner and owner.workspace_id == p.workspace_id and owner.app_id == row.app_id and
                   _visible(db, p, app, owner, versions))
        busy.append(dict(task_id=record.task_id, number=_key(record.equipment_id),
                         title=owner.title if visible else '', crew=record.crew, start_at=record.start_at,
                         end_at=record.end_at, adjustable=False, version=record.id, issued=False))
    for number, machine in machines.items():
        clashes = [entry for entry in busy if entry['number'] == number]
        blocked = ''
        if _unresolved(checks[number]):
            blocked = '停用或待维保复验'
        elif not machine.get('checked'):
            blocked = '缺少有效的可用检查'
        elif any(not entry['adjustable'] for entry in clashes):
            blocked = '等待归还' if any(i['issued'] for i in clashes) else '已占用'
        machine.update(blocked=blocked, conflicts=clashes)
    return machines, busy


def _impact(machine, crew, busy):
    return [entry for entry in busy
            if entry in machine['conflicts'] or crew and _crew_key(entry['crew']) == _crew_key(crew)]


def _card(item):
    if not item['title']:
        return dict(title='其他版本的安排', adjustable=False)
    return {k: item[k] for k in ('task_id', 'title', 'crew', 'start_at', 'end_at', 'adjustable')}


def _option(machine, start, end, crew, busy):
    affected = _impact(machine, crew, busy)
    denied = machine['blocked']
    if not denied and any(not entry['adjustable'] for entry in affected):
        denied = '人员或班组已占用'
    token = digest(dict(machine={k: v for k, v in machine.items() if k != 'conflicts'},
                        start=start, end=end, crew=crew, affected=sorted(affected, key=lambda i: i['task_id'])))
    return {**machine, 'blocked': denied, 'conflicts': [_card(i) for i in affected], 'plan': token}


def _can_request(app, row, actor_id):
    if (app.get('execution') != 'agents' or row.status != 'in_progress'
            or row.accepted_by != actor_id or _current(app, row)[2]['user_id'] != actor_id):
        return False
    code = (_form(app, row) or {}).get('code')
    return code == 'response' or (code == 'smoke' and
        app['coordination'].get(row.business_key, {}).get(row.current_step_id) == 'dispatch')


def _targets(record, user_id):
    # Releases before per-work-order acknowledgements stored a single task id.
    value = record.data.get('inbox', {}).get(user_id, [])
    return [value] if isinstance(value, str) else list(value)


def _record_view(db, p, app, row, rec, versions):
    owner = db.get(IndustryTask, rec.task_id)
    if not owner or owner.workspace_id != p.workspace_id or owner.app_id != app['id']:
        return None
    if not _visible(db, p, app, owner, versions):
        return None
    affected = []
    for ident in rec.data['affected']:
        task = db.get(IndustryTask, ident)
        if task and task.workspace_id == p.workspace_id and task.app_id == app['id'] and _visible(db, p, app, task, versions):
            affected.append(dict(task_id=task.id, title=task.title))
    manager, mine = p.role == 'admin', p.user_id == rec.actor_id
    inbox = _targets(rec, p.user_id)
    return dict(id=rec.id, state=rec.state, task_id=rec.task_id, title=owner.title, equipment_id=rec.equipment_id,
                crew=rec.crew, start_at=rec.start_at, end_at=rec.end_at, reason=rec.data['reason'],
                affected=affected, affected_here=row.id != owner.id, can_ack=row.id in inbox,
                can_approve=manager and not mine and rec.state == 'requested',
                can_decline=manager and rec.state == 'requested',
                can_withdraw=mine and rec.state == 'requested',
                can_release=(manager or mine) and rec.state == 'reserved',
                resolved_at=rec.data.get('resolved_at'))


@router.get('/dispatch-inbox')
def inbox(app_id: str, p: P, db: DB, response: Response):
    response.headers['Cache-Control'] = 'no-store'
    app = load_app(db, p, app_id)
    notices = []
    versions = {app['release_id']: app}
    waiting = IndustryDispatch.data['inbox'].op('?')(p.user_id)
    if p.role == 'admin':
        waiting = waiting | ((IndustryDispatch.state == 'requested') & (IndustryDispatch.actor_id != p.user_id))
    for rec in db.scalars(select(IndustryDispatch).where(
            IndustryDispatch.workspace_id == p.workspace_id, IndustryDispatch.app_id == app_id, waiting
    ).order_by(IndustryDispatch.created_at.desc())):
        pending = p.role == 'admin' and rec.state == 'requested' and rec.actor_id != p.user_id
        targets = [rec.task_id] if pending else _targets(rec, p.user_id)
        for target in targets:
            row = db.get(IndustryTask, target)
            if (row and row.app_id == app_id and row.workspace_id == p.workspace_id and
                    _visible(db, p, app, row, versions)):
                notices.append(dict(task_id=row.id, title=row.title, equipment_id=rec.equipment_id,
                                    state=rec.state, id=rec.id))
    return notices


class ScheduleCheck(Contract):
    start: str = Field(pattern=_STRICT_TIME)
    end: str = Field(pattern=_STRICT_TIME)
    crew: str = Field(default='', max_length=100, pattern=r'^[^\x00]*$')


@router.post('/tasks/{task_id}/dispatch/check')
def preview(app_id: str, task_id: str, body: ScheduleCheck, p: P, db: DB, response: Response):
    # Names must not be sent as part of the URL or retained in access logs.
    return _schedule(app_id, task_id, p, db, response, body.start, body.end, body.crew)


@router.get('/tasks/{task_id}/dispatch')
def schedule(app_id: str, task_id: str, p: P, db: DB, response: Response,
             start: str | None = Query(default=None, pattern=_STRICT_TIME),
             end: str | None = Query(default=None, pattern=_STRICT_TIME)):
    return _schedule(app_id, task_id, p, db, response, start, end, '')


def _schedule(app_id, task_id, p, db, response, start, end, crew):
    response.headers['Cache-Control'] = 'no-store'
    app = load_task_app(db, p, app_id, task_id)
    row = _one(db, app, p, task_id)
    versions = {app['release_id']: app}
    records = []
    related = (IndustryDispatch.task_id == row.id) | IndustryDispatch.data['affected'].op('?')(row.id)
    for rec in db.scalars(_records(row).where(related).order_by(IndustryDispatch.created_at.desc())):
        item = _record_view(db, p, app, row, rec, versions)
        if item:
            records.append(item)
    can_request = _can_request(app, row, p.user_id)
    # Inform the applicant before they commit. A pending request can still be
    # withdrawn or approved after a second active administrator is assigned.
    availability = {}
    if can_request or any(i['can_withdraw'] for i in records):
        admin = db.scalar(select(User.id).join(Membership, Membership.user_id == User.id).where(
            Membership.workspace_id == p.workspace_id, Membership.role == 'admin',
            User.id != p.user_id, User.active.is_(True)).limit(1))
        availability['has_approver'] = admin is not None
    if not can_request:
        return dict(records=records, can_request=False, **availability)
    local = _local()
    start = start or local.isoformat(timespec='minutes')
    end = end or (local + timedelta(hours=1)).isoformat(timespec='minutes')
    _period(start, end)
    crew = unicodedata.normalize('NFKC', crew).strip()
    machines, busy = _inventory(db, p, app, row, start, end)
    choices = [_option(item, start, end, crew.strip(), busy) for item in machines.values()]
    choices.sort(key=lambda i: (bool(i['blocked']), bool(i['conflicts']), i['equipment_id']))
    return dict(records=records, can_request=True, start_at=start, end_at=end, choices=choices, **availability)


def _plan(db, p, app, row, machine, crew, start, end, token):
    _period(start, end)
    machines, busy = _inventory(db, p, app, row, start, end)
    option = machines.get(_key(machine))
    if option:
        option = _option(option, start, end, crew, busy)
    if not option or option['plan'] != token:
        raise HTTPException(409, '机具检查或排期已变化，请重新查看安排。')
    if option['blocked']:
        raise HTTPException(409, option['blocked'] + '，请选择其他安排。')
    return option


def _apply(db, p, app, row, body):
    if not _can_request(app, row, p.user_id):
        raise HTTPException(403, '请由本次核查的调度签收人安排。')
    if not body.reason.strip() or not body.crew.strip():
        raise HTTPException(422, '请填写人员或班组和用途。')
    crew = unicodedata.normalize('NFKC', body.crew).strip()
    if not crew or len(crew) > 100 or any(unicodedata.category(c)[0] == 'C' for c in crew):
        raise HTTPException(422, '请核对人员或班组名称。')
    option = _plan(db, p, app, row, body.equipment_id, crew, body.start_at, body.end_at, body.plan)
    conflict = bool(option['conflicts'])
    if conflict != (body.action == 'request'):
        raise HTTPException(409, '有排期冲突时须先提交调整申请。')
    for other in db.scalars(_records(row).filter_by(task_id=row.id, state='requested')):
        if (_overlap(other, body.start_at, body.end_at) and
                (_key(other.equipment_id) == _key(body.equipment_id) or _crew_key(crew) == _crew_key(other.crew))):
            raise HTTPException(409, '该安排已有待确认申请，请先核对原申请。')
    rec = IndustryDispatch(workspace_id=p.workspace_id, app_id=row.app_id, task_id=row.id,
                           actor_id=p.user_id, equipment_id=option['equipment_id'], crew=crew,
                           state='requested' if conflict else 'reserved',
                           start_at=body.start_at, end_at=body.end_at,
                           data=dict(reason=body.reason.strip(), plan=body.plan, inbox={},
                                     step_id=row.current_step_id, accepted_at=row.accepted_at.isoformat(),
                                     affected=[i['task_id'] for i in option['conflicts']]))
    db.add(rec)
    db.flush()
    return rec


def _notify(db, p, app, rec):
    result = {}
    for task_id in rec.data['affected']:
        source = load_task_app(db, p, app['id'], task_id)
        task = _one(db, source, p, task_id)
        # Inform the original planner and the current handling position.
        owners = {task.history[2].get('user_id')}
        if task.status != 'completed':
            owners.add(_current(source, task)[2]['user_id'])
        for user in owners - {None}:
            result.setdefault(user, []).append(task.id)
    result.setdefault(rec.actor_id, [rec.task_id])
    return result


def _change(db, p, app, row, body):
    rec = db.scalar(_records(row).filter_by(id=str(body.dispatch_id)).with_for_update())
    if not rec or (rec.task_id != row.id and row.id not in rec.data['affected']):
        raise HTTPException(404, '未找到本工单的资源安排。')
    manager, mine = p.role == 'admin', p.user_id == rec.actor_id
    action = body.action
    recipients = dict(rec.data['inbox'])
    if action == 'ack':
        targets = _targets(rec, p.user_id)
        if row.id not in targets or body.expected_state != rec.state:
            raise HTTPException(409, '通知已更新，请刷新核对。')
        targets.remove(row.id)
        if targets:
            recipients[p.user_id] = targets
        else:
            recipients.pop(p.user_id)
        rec.data = {**rec.data, 'inbox': recipients}
        return rec
    if rec.task_id != row.id or not (manager or action in ('withdraw', 'release') and mine):
        raise HTTPException(403, '请由有权限的人员在核查任务中办理。')
    if rec.state != ('reserved' if action == 'release' else 'requested'):
        raise HTTPException(409, '资源安排已变化，请刷新核对。')
    if action == 'approve':
        if mine:
            raise HTTPException(403, '不能批准本人提交的调度申请，请由另一名管理员审批。')
        if (not _can_request(app, row, rec.actor_id)
                or rec.data.get('step_id') != row.current_step_id
                or rec.data.get('accepted_at') != row.accepted_at.isoformat()):
            raise HTTPException(409, '原调度签收人或办理步骤已变化，请退回申请。')
        # The manager must confirm exactly the same affected orders. A new
        # inspection, start of work, departure or changed booking invalidates it.
        _plan(db, p, app, row, rec.equipment_id, rec.crew, rec.start_at, rec.end_at, rec.data['plan'])
        recipients = _notify(db, p, app, rec)
        rec.state = 'reserved'
    elif action == 'release':
        if rec.data['affected']:
            recipients = _notify(db, p, app, rec)
        rec.state = 'released'
    elif action == 'decline':
        rec.state, recipients = 'declined', {rec.actor_id: [row.id]}
    else:
        if not mine:
            raise HTTPException(403, '请由申请人撤回。')
        rec.state = 'withdrawn'
    rec.data = {**rec.data, 'inbox': recipients, 'resolved_at': now().isoformat()}
    return rec


@router.post('/tasks/{task_id}/dispatch')
def change(app_id: str, task_id: str, body: DispatchCommand, p: P, db: DB, response: Response):
    response.headers['Cache-Control'] = 'no-store'
    # Acquire the same application lock as the signed equipment, return and
    # production forms. There is no window between availability and booking.
    if body.action == 'decline' and p.role == 'admin':
        # An active administrator can close an obsolete request even after
        # the original operator loses access. This path cannot reserve assets.
        scoped(db, DomainInstance, app_id, p, True)
        app = load_task_app(db, p, app_id, task_id)
        _member_names(db, p, set(), lock=True)
    else:
        app = load_task_app(db, p, app_id, task_id, for_write=True)
    row = _one(db, app, p, task_id, lock=True)
    request_id = str(body.request_id)
    fingerprint = digest(dict(dispatch=row.id, command=body.model_dump(mode='json')))
    receipt = db.scalar(select(IndustryTaskRequest).filter_by(
        workspace_id=p.workspace_id, app_id=app_id, request_id=request_id))
    if receipt:
        if receipt.actor_id != p.user_id or receipt.request_hash != fingerprint:
            raise HTTPException(409, '请求与原安排不一致，请刷新核对。')
        return dict(saved=True)
    if body.action in ('request', 'reserve'):
        record = _apply(db, p, app, row, body)
    else:
        record = _change(db, p, app, row, body)
    db.add(IndustryTaskRequest(workspace_id=p.workspace_id, app_id=app_id, task_id=row.id,
                               actor_id=p.user_id, request_id=request_id, request_hash=fingerprint))
    audit(db, p, 'industry.dispatch.' + body.action, row.id,
          dict(dispatch_id=record.id, affected=record.data['affected'], state=record.state,
               recipients=list(record.data['inbox']), request_id=request_id))
    db.commit()
    return dict(saved=True)

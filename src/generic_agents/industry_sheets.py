"""Structured input, internal referrals and scheduling for confirmed trial flows."""
from datetime import datetime
import re
import unicodedata
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Response
from pydantic import Field, StringConstraints
from sqlalchemy import ForeignKey, Index, String, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .contracts import Contract, digest
from .forest_catalog import registry
from .industry_preview import load_app, load_task_app
from .industry_task_models import IndustryTask
from .models import Base, Row, Scoped
from .setup_api import DB, P


class IndustrySheet(Row, Scoped, Base):
    __tablename__ = 'industry_sheets'
    __table_args__ = (Index('ix_sheet_booking', 'workspace_id', 'app_id', 'equipment_id'),)
    task_id: Mapped[str] = mapped_column(ForeignKey('industry_tasks.id'), unique=True)
    app_id: Mapped[str] = mapped_column(ForeignKey('domain_instances.id'))
    parent_id: Mapped[str | None] = mapped_column(ForeignKey('industry_tasks.id'), index=True)
    draft: Mapped[dict] = mapped_column(JSONB, default=dict)
    equipment_id: Mapped[str | None] = mapped_column(String(100))
    start_at: Mapped[str | None] = mapped_column(String(16))
    end_at: Mapped[str | None] = mapped_column(String(16))


Answers = dict[Annotated[str, StringConstraints(pattern=r'^[a-z][a-z0-9_]{0,49}$')],
               Annotated[str, StringConstraints(max_length=600, pattern=r'^[^\x00]*$')]]


class Suggestion(Contract):
    version: int = Field(strict=True, ge=1)
    step_id: str = Field(min_length=1, max_length=256)
    answers: Answers = Field(default_factory=dict, max_length=16)


router = APIRouter(prefix='/api/industry-apps')


def _form(app, row):
    return next(b for b in app['businesses'] if b['key'] == row.business_key).get('sheet')


def _query(row):
    return select(IndustrySheet).where(IndustrySheet.workspace_id == row.workspace_id,
                                       IndustrySheet.app_id == row.app_id, IndustrySheet.task_id == row.id)


def prepare_sheet(db, p, app, row, parent_id, *, reference=None):
    from .industry_objects import resolve_binding
    parent = None
    form = _form(app, row)
    if not form and not parent_id and not reference:
        return
    if parent_id:
        from .industry_tasks import _one
        pinned = load_task_app(db, p, app['id'], str(parent_id))
        parent = _one(db, pinned, p, str(parent_id), lock=True)
        source = _form(pinned, parent)
        # Earlier releases already contain both reviewed forms but lack this shortcut.
        repair = (app.get('execution') == 'agents' and source and form and
                  (source['code'], form['code']) == ('storm', 'tending'))
        if (not source or not form or parent.id == row.id or
                (not repair and form['code'] not in source['follow_up']) or not parent.history):
            raise HTTPException(422, '请从已有办理记录的关联业务发起。')
        if parent.status != 'completed' and parent.accepted_by != p.user_id:
            raise HTTPException(403, '办理中的事项请由当前签收人发起关联任务。')
    return parent.id if parent else None, resolve_binding(db, p, app, row, parent, reference)


def store_sheet(db, row, prepared):
    from .industry_objects import bind
    if prepared is None:
        return
    parent_id, binding = prepared
    bind(db, row, binding)
    db.add(IndustrySheet(workspace_id=row.workspace_id, app_id=row.app_id, task_id=row.id,
                         parent_id=parent_id))


def create_sheet(db, p, app, row, parent_id, *, reference=None):
    store_sheet(db, row, prepare_sheet(db, p, app, row, parent_id, reference=reference))


def submitted(row):
    return {key: value for item in row.history for key, value in item.get('answers', {}).items()}


def _card(app, row):
    biz = next(b for b in app['businesses'] if b['key'] == row.business_key)
    step = next((s for s in biz['steps'] if s['id'] == row.current_step_id), None)
    return dict(id=row.id, title=row.title, subject=row.subject, business=biz['name'],
                stage=step['name'] if step else '已归档', result=row.history[-1]['note'] if row.history else '')


def sheet_view(db, app, p, row, result):
    if not _form(app, row):
        return result
    sheet = db.scalar(_query(row))
    if sheet is None:
        raise HTTPException(409, '未找到已保存的业务表单，请重新读取任务。')
    if result['can_handle'] and row.accepted_by == p.user_id:
        answers = dict(sheet.draft)
        basis = answers.pop('_basis', None)
        if basis is not None:
            result['draft_basis'] = basis
        result['answers'] = answers
        if answers and row.note and _form(app, row)['code'] != 'smoke':
            # Recover an untouched suggestion without booking equipment on a read.
            try:
                _, text, *_ = _evaluate(app, row, answers, final=True)
            except HTTPException:
                pass  # Partial drafts remain editable.
            else:
                if row.note == text:
                    result['draft_advice'] = text
    # A referral can start under a different release than its parent. Check
    # access at both ends and label each card using its own workflow.
    versions = {app['release_id']: app}

    def visible_card(task):
        if task.release_id not in versions:
            try:
                versions[task.release_id] = load_app(db, p, app['id'], release_id=task.release_id)
            except HTTPException as error:
                if error.status_code != 404:
                    raise
                versions[task.release_id] = None
        pinned = versions[task.release_id]
        from .industry_objects import visible
        return _card(pinned, task) if pinned and visible(pinned, p, task.business_key) else None

    cases = select(IndustryTask).where(IndustryTask.workspace_id == p.workspace_id,
                                       IndustryTask.app_id == app['id'])
    if sheet.parent_id:
        parent = db.scalar(cases.where(IndustryTask.id == sheet.parent_id))
        if parent and (card := visible_card(parent)):
            result['parent'] = card
    related = cases.join(IndustrySheet, IndustrySheet.task_id == IndustryTask.id).where(
        IndustrySheet.parent_id == row.id, IndustrySheet.workspace_id == p.workspace_id,
        IndustrySheet.app_id == app['id']).order_by(IndustryTask.created_at)
    result['children'] = [card for child in db.scalars(related) if (card := visible_card(child))]
    return result


def _equipment_number(value):
    # Preserve case for display. Match the normalized, case-folded booking key.
    number = unicodedata.normalize('NFKC', value).strip()
    if (not number or len(number.casefold()) > 100 or
            any(unicodedata.category(c)[0] == 'C' for c in number)):
        raise HTTPException(422, '请填写不超过 100 字符的机具编号，不含隐藏字符。')
    return number


def _validate(fields, answers, *, final):
    if set(answers) - {f['key'] for f in fields}:
        raise HTTPException(422, '表单与当前步骤不符，请重新读取。')
    clean = {}
    for f in fields:
        label, kind = f['label'], f['kind']
        value = answers.get(f['key'], '').strip()
        if not value:
            if final and f['required']:
                raise HTTPException(422, f'请补充“{label}”。')
            continue
        if f['key'] == 'equipment_id':
            value = _equipment_number(value)
        if kind == 'number':
            if not re.fullmatch(r'-?[0-9]{1,15}(?:\.[0-9]{1,8})?', value):
                raise HTTPException(422, f'“{label}”请填写数字，最多 15 位整数、8 位小数。')
            for k, word in (('minimum', '小于'), ('maximum', '大于')):
                bound = f[k]
                if bound is not None and (Decimal(value) < Decimal(bound) if k=='minimum'
                                          else Decimal(value) > Decimal(bound)):
                    raise HTTPException(422, f'“{label}”不能{word} {bound}。')
        if kind == 'select' and value not in f['choices']:
            raise HTTPException(422, f'请重新选择“{label}”。')
        if kind in ('date', 'datetime'):
            pattern = '%Y-%m-%d' if kind == 'date' else '%Y-%m-%dT%H:%M'
            try:
                if datetime.strptime(value, pattern).strftime(pattern) != value:
                    raise ValueError()
            except ValueError:
                raise HTTPException(422, f'请核对“{label}”的日期和时间。') from None
        clean[f['key']] = value
    return clean


_PRODUCTION = {'planting', 'harvest', 'fruit'}


def _booking_code(db, app, task, cache):
    # Occupancy and maintenance blocks belong to the same physical equipment
    # across releases. Expose only a conflict, never another version's details.
    from .models import InstanceRelease
    if task.release_id not in cache:
        source = app
        if task.release_id != app['release_id']:
            release = db.get(InstanceRelease, task.release_id)
            source = release.data.get('snapshot') if release else None
            if (not source or release.workspace_id != task.workspace_id or release.instance_id != app['id']
                    or source.get('workspace_id') != task.workspace_id or digest(source) != release.configuration_hash):
                raise HTTPException(409, '未能核对机具安排，请先检查关联业务。')
        cache[task.release_id] = {b['key']: b.get('sheet', {}).get('code') for b in source['businesses']}
    return cache[task.release_id].get(task.business_key)


def _machine_records(db, row, app, number):
    codes = {}
    # Old forms did not index IDs on unissued machines. Include their signed
    # inspections too, without considering any user's draft.
    legacy = IndustrySheet.equipment_id.is_(None) & (
        IndustryTask.history[0]['answers']['equipment_id'].astext.is_not(None))
    records = db.execute(select(IndustryTask, IndustrySheet).join(
        IndustrySheet, IndustrySheet.task_id == IndustryTask.id).where(
        IndustrySheet.workspace_id == row.workspace_id, IndustrySheet.app_id == row.app_id,
        IndustryTask.workspace_id == row.workspace_id, IndustryTask.app_id == row.app_id,
        (IndustrySheet.equipment_id == number) | legacy))
    for task, booking in records:
        values = submitted(task)
        if unicodedata.normalize('NFKC', values.get('equipment_id', '')).strip().casefold() == number:
            code = _booking_code(db, app, task, codes)
            if code in _PRODUCTION | {'equipment'}:
                yield task, booking, code, values


def _unresolved(records):
    # Only server-stamped submissions count. A later 'available' checkbox,
    # closing the originating task or a draft cannot erase a failure.
    stopped = cleared = ''
    for task, _, code, _ in records:
        for entry in task.history:
            answers = entry.get('answers', {})
            at = entry['completed_at']
            if code in _PRODUCTION:
                if answers.get('variance') == '机具故障' or answers.get('incident') == '设备故障':
                    stopped = max(stopped, at)
            elif (answers.get('availability') in ('故障', '待保养')
                  or answers.get('return_check') in ('故障停用', '需保养')
                  or answers.get('result') in ('停用待修', '停用保养', '维保后待复验', '维保复验未通过')):
                stopped = max(stopped, at)
            elif (task.status == 'completed' and answers.get('result') == '维保复验合格'
                  and answers.get('maintenance', '').strip()):
                cleared = max(cleared, at)
    return bool(stopped and stopped >= cleared)


def _shared_slot(db, app, row, owner, records, data, start, end):
    if not owner.parent_id or data.get('movement') != '领用':
        return None
    parent = db.scalar(select(IndustryTask).where(
        IndustryTask.id == owner.parent_id, IndustryTask.workspace_id == row.workspace_id,
        IndustryTask.app_id == row.app_id))
    if parent is None:
        raise HTTPException(409, '关联作业已变化，请重新读取任务。')
    if _booking_code(db, app, parent, {}) not in _PRODUCTION:
        return None
    # Never let the child claim a slot before the production supervisor signs
    # it. Check both the normalized booking and the original submitted answers.
    for task, booked, _, signed in records:
        if (task.id == parent.id and booked.equipment_id
                and (booked.start_at, booked.end_at) == (start, end)
                and (signed.get('start_at'), signed.get('end_at')) == (start, end)):
            return parent.id
    raise HTTPException(422, '请核对生产单已安排的机具编号和起止时间，确认一致后再领用。如无需领用，请选未出库。')


def _check_occupancy(records, row, shared, start, end):
    for task, other, previous_code, previous in records:
        if task.id == row.id or not other.start_at or not other.end_at:
            continue
        title = task.title if task.release_id == row.release_id else '其他版本的作业'
        if shared:
            # One direct issue can fulfil the exact approved production slot.
            # A sibling, unrelated task or a second issue is still independent.
            if task.id == shared:
                continue
            if (other.parent_id == shared and previous_code == 'equipment'
                    and previous.get('movement') == '领用' and (other.start_at, other.end_at) == (start, end)):
                raise HTTPException(422, f'该关联作业已有领用记录“{title}”，请勿重复领用。')
        if task.status == 'completed':
            continue
        # A submitted return releases the unused tail of an independent slot.
        # Keep the original plan and signed actual time unchanged for review.
        free_at = previous.get('returned_at') or other.end_at
        if (previous_code == 'equipment' and previous.get('movement') in ('领用', '调拨')
                and not previous.get('returned_at') and other.start_at < end):
            from .industry_dispatch import _local
            if free_at <= _local().isoformat(timespec='minutes'):
                raise HTTPException(422, f'机具已安排给“{title}”，逾期未归还，请先核对归还记录。')
        if other.start_at < end and free_at > start:
            raise HTTPException(422, f'该时段机具已安排给“{title}”。请改期或选择其他机具。')


def _book(db, row, data, sheet, *, app, code, index):
    if index == 2 and code in _PRODUCTION | {'equipment'}:
        from .industry_dispatch import check_booking, check_crew_booking
        check_booking(db, row, data)
        if not data.get('equipment_id'):
            check_crew_booking(db, app, row, data)
    if not data.get('equipment_id') or code not in _PRODUCTION | {'equipment'}:
        return
    # Never re-authorize an old booking while signing a return, reporting a
    # fault or closing work. These steps must remain possible after a stop.
    if index == 3 or (index == 4 and data.get('result') != '正常入库'):
        return
    # Older tasks may already have an invalid ID in immutable history. Still
    # permit an unsuccessful check and a signed non-issue to close the task.
    if code == 'equipment' and ((index == 1 and data.get('availability') != '可用')
                                or data.get('movement') == '未出库'):
        return
    number = _equipment_number(data['equipment_id']).casefold()
    if index == 0 and code == 'equipment':
        if sheet is not None:
            sheet.equipment_id = number  # Search key only. No slot yet.
        return
    records = list(_machine_records(db, row, app, number))
    if _unresolved(records):
        raise HTTPException(422, '该机具已停用。请在机械库登记故障或待保养，选择未出库，填写维保记录并确认复验合格后再用。')
    if index != 2:
        return
    start, end = data.get('start_at'), data.get('end_at')
    if not start or not end or start >= end:
        raise HTTPException(422, '请核对机具使用时段。')
    # load_app(for_write=True) serializes reservations per trial. Suggestions
    # read the same parent link but must never claim a slot.
    owner = sheet if sheet is not None else db.scalar(_query(row))
    if owner is None:
        raise HTTPException(409, '业务表单不可用，请重新读取。')
    shared = _shared_slot(db, app, row, owner, records, data, start, end)
    _check_occupancy(records, row, shared, start, end)
    check_crew_booking(db, app, row, data, shared)
    if sheet is not None:
        sheet.equipment_id, sheet.start_at, sheet.end_at = number, start, end


def _evaluate(app, row, answers, *, final):
    biz = next(b for b in app['businesses'] if b['key'] == row.business_key)
    form = biz.get('sheet')
    if not form or form['code']=='smoke':
        raise HTTPException(422, '此步骤没有专业表单。')
    index = next(i for i, s in enumerate(biz['steps']) if s['id'] == row.current_step_id)
    fields = form['fields'][index]
    cleaned = _validate(fields, answers, final=final)
    if not final:
        return cleaned, None, None, index
    values = {**submitted(row), **cleaned}
    code = form['code']
    try:
        spec, advise = registry()[code]
        if form['revision'] != 1 or fields != spec['steps'][index]['fields']:
            raise HTTPException(409, '业务规则已更新，请保留草稿并核对应用版本。')
        text = advise(code, index, values)
    except ValueError as err:
        raise HTTPException(422, str(err)) from None
    return cleaned, text, values, index


def recommendation(db, app, row, answers, *, final=True, sheet=None):
    cleaned, text, values, index = _evaluate(app, row, answers, final=final)
    if final:
        _book(db, row, values, sheet, app=app, code=_form(app, row)['code'], index=index)
    return cleaned, text


def record_answers(db, app, row, body):
    form = _form(app, row)
    if not form or form['code'] == 'smoke':
        if body.answers:
            raise HTTPException(422, '当前步骤没有这些表单项。')
        return {}
    sheet = db.scalar(_query(row).with_for_update())
    if not sheet:
        raise HTTPException(409, '业务表单不可用，请重新读取。')
    saved = dict(sheet.draft)
    previous_basis = saved.pop('_basis', {})
    answers = body.answers if 'answers' in body.model_fields_set else saved
    saving = body.action=='save'
    if not saving and previous_basis and 'answers' not in body.model_fields_set:
        if any(previous_basis.get(key) != getattr(body, key)
               for key in ('origin_token', 'comparison_revision')):
            raise HTTPException(409, '依据已更新，请重新核对草稿再提交。')
    clean, advice = recommendation(db, app, row, answers, final=not saving, sheet=sheet)
    # A receipt belongs to the signed step. Keep an unfinished draft pinned
    # to what its author actually saw, outside the business answers.
    sheet.draft = dict(clean) if saving else {}
    if saving:
        basis = {k: getattr(body, k) if k in body.model_fields_set else previous_basis.get(k)
                 for k in ('origin_token', 'comparison_revision')}
        if any(basis.values()) or previous_basis or 'origin_token' in body.model_fields_set:
            sheet.draft = {**clean, '_basis': basis}
    return {} if saving else dict(answers=clean, suggestion=advice)


@router.post('/{app_id}/tasks/{task_id}/suggestion')
def suggest(app_id: str, task_id: str, body: Suggestion, p: P, db: DB, response: Response):
    from .industry_tasks import _current, _one
    response.headers['Cache-Control'] = 'no-store'
    app = load_task_app(db, p, app_id, task_id)
    row = _one(db, app, p, task_id)
    if row.status != 'in_progress' or p.user_id != row.accepted_by or _current(app, row)[2]['user_id'] != p.user_id:
        raise HTTPException(403, '仅当前签收人可核对本步资料。')
    if (body.version, body.step_id) != (row.version, row.current_step_id):
        raise HTTPException(409, '办理进度已更新，请刷新后重新核对。')
    _, advice = recommendation(db, app, row, body.answers)
    return {'suggestion': advice, 'version': row.version}

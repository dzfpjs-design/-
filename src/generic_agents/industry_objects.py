"""Verified outcomes stay with the explicit object selected by the operator."""
from datetime import date, datetime, timedelta, timezone
from uuid import UUID

from fastapi import APIRouter, HTTPException, Response
from pydantic import Field
from sqlalchemy import select

from .contracts import Contract, digest
from .industry_preview import load_app, load_task_app
from .industry_task_models import IndustryObjectRecord as Record, IndustryTask, IndustryTaskRequest
from .models import now
from .services import audit
from .setup_api import DB, P

router = APIRouter(prefix='/api/industry-apps/{app_id}')
_CHINA = timezone(timedelta(hours=8))
_HANDOFF = {('storm', 'tending'): ('storm_action', '提交修复建议'),
            ('tending', 'planting'): ('approval', '纳入经营计划')}


def code_of(app, key):
    b = next((b for b in app['businesses'] if b['key'] == key), {})
    return (b.get('sheet') or {}).get('code')


def visible(app, p, key):
    if p.role == 'admin' or code_of(app, key) != 'wildlife':
        return True
    from .industry_tasks import _responsible
    business = next(b for b in app['businesses'] if b['key'] == key)
    return any((_responsible(app, s) or {}).get('user_id') == p.user_id for s in business['steps'])


def guard(app, p, key):
    if not visible(app, p, key):
        raise HTTPException(404, '当前应用没有这项任务。')


def _record(db, row):
    return db.scalar(select(Record).where(Record.workspace_id == row.workspace_id,
        Record.app_id == row.app_id, Record.task_id == row.id))


def _new(db, row, origin=None, root=None):
    record = Record(workspace_id=row.workspace_id, task_id=row.id, app_id=row.app_id,
                    root_id=root or row.id, origin_id=origin, revisions=[])
    db.add(record)
    return record


def _valid(item):
    return bool(item and not item.get('withdrawn') and
                date.fromisoformat(item['until']) >= now().astimezone(_CHINA).date())


def _last(record):
    return record.revisions[-1] if record and record.revisions else None


def _answers(row):
    return {k: v for h in row.history for k, v in h.get('answers', {}).items()}


def _pair_allowed(parent, code, target):
    rule = _HANDOFF.get((code, target))
    if not rule:
        return True
    return parent.status == 'completed' and _answers(parent).get(rule[0]) == rule[1]


def resolve_binding(db, p, app, row, parent=None, reference=None):
    """Validate an explicit origin before deciding whether a new task is needed."""
    code = code_of(app, row.business_key)
    if not code or app.get('execution') != 'agents':
        if reference:
            raise HTTPException(422, '本业务没有可选档案。')
        return
    if reference and parent:
        raise HTTPException(422, '关联任务沿用原档案，请勿另选。')
    if not parent and not reference:
        return {}
    from .industry_tasks import _one
    source_id = parent.id if parent else str(reference)
    pinned = load_task_app(db, p, app['id'], source_id)
    source = _one(db, pinned, p, source_id)
    source_code = code_of(pinned, source.business_key)
    if (not source_code or source.id == row.id or
            ('wildlife' in (source_code, code) and code != source_code)):
        raise HTTPException(422, '物种记录请在原监测业务中续办。')
    linked = _record(db, source)
    pair = (source_code, code)
    if pair in _HANDOFF:
        if not parent or not _pair_allowed(source, source_code, code) or not _valid(_last(linked)):
            raise HTTPException(409, '请先核对原任务的审核意见及有效期，再从原任务发起。')
    if source.subject != row.subject:
        if reference or pair in _HANDOFF or (source_code == 'pest' and code == 'pest'):
            raise HTTPException(422, '对象与原档案不符，请核对涉及对象或地点。')
        # A machine issued against a stand operation is a different object.
        return {}
    if reference and (not linked or source.status != 'completed' or not _valid(_last(linked))):
        raise HTTPException(409, '档案意见已变化，请重新选择。')
    if parent and pair in _HANDOFF:
        duplicate = db.scalar(select(IndustryTask.id).join(Record, Record.task_id == IndustryTask.id)
            .where(Record.workspace_id == p.workspace_id, Record.app_id == app['id'],
                   Record.origin_id == source_id, IndustryTask.business_key == row.business_key,
                   IndustryTask.status != 'completed').limit(1))
        if duplicate:
            raise HTTPException(409, '已有进行中的后续任务，请返回原任务查看。')
    return dict(origin=source_id, root=linked.root_id if linked else source_id)


def bind(db, row, binding):
    if binding is not None:
        _new(db, row, **binding)


def archive(db, app, row):
    if not code_of(app, row.business_key) or app.get('execution') != 'agents':
        return
    record = _record(db, row) or _new(db, row)
    final = row.history[-1]
    if record.revisions or final.get('agent') or not final.get('user_id'):
        return
    record.revisions = [dict(note=final['note'], role=final['role'], at=final['completed_at'],
        until=(row.completed_at.astimezone(_CHINA).date() + timedelta(days=365)).isoformat(),
        reason='', withdrawn=False)]


def _rows(db, workspace, app_id):
    return select(Record, IndustryTask).join(IndustryTask, IndustryTask.id == Record.task_id).where(
        Record.workspace_id == workspace, Record.app_id == app_id,
        IndustryTask.workspace_id == workspace, IndustryTask.app_id == app_id)


def _allowed(db, p, versions, row):
    if row.release_id not in versions:
        try:
            versions[row.release_id] = load_app(db, p, row.app_id, release_id=row.release_id)
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
            versions[row.release_id] = None
    app = versions[row.release_id]
    return app if app and visible(app, p, row.business_key) else None


def _facts(row, business):
    """Show the signed evidence beside the conclusion; do not parse free text."""
    keys = {
        'storm': ('fallen', 'washout', 'storm_action'), 'pest': ('diagnosis', 'review_date', 'result'),
        'tending': ('measure', 'approval', 'monitoring'), 'planting': ('actual_area', 'verdict', 'followup'),
        'harvest': ('plan_ref', 'actual_area', 'verdict'), 'patrol': ('comparison', 'finding', 'disposal'),
        'carbon': ('base_stock', 'current_stock', 'unit'), 'equipment': ('equipment_id', 'return_check', 'result'),
        'fruit': ('actual_kg', 'incident', 'decision'), 'document': ('record_ref', 'handling', 'document_action'),
        'joint': ('participants', 'receipt', 'joint_review'), 'risk': ('risk_window', 'warning', 'risk_action'),
        'response': ('fire_state', 'progress', 'response_action'), 'wildlife': ('observed_at', 'species', 'decision')}
    form = business['sheet']
    labels = {f['key']: f['label'] for group in form['fields'] for f in group}
    facts = _answers(row)
    return [dict(label=labels[key], value=facts[key]) for key in keys.get(form['code'], ())
            if key in labels and facts.get(key)]


def _card(record, row, app):
    b = next(b for b in app['businesses'] if b['key'] == row.business_key)
    last = _last(record)
    return dict(task=row.id, title=row.title, business=b['name'], code=b['sheet']['code'],
                facts=_facts(row, b), version=len(record.revisions), valid=_valid(last), latest=last,
                completed=row.status == 'completed', photos=sum(len(s.get('attachment_ids', [])) for s in row.history))


def _editable(row, p):
    return row.status == 'completed' and bool(row.history) and (
        p.role == 'admin' or row.history[-1].get('user_id') == p.user_id)


def _digest(record):
    return digest({'id': record.task_id, 'last': _last(record)})


def _carry(code, target, row, latest):
    a = _answers(row)
    if (code, target) == ('storm', 'tending'):
        damage = '、'.join(f"{label}{a[k]}{unit}" for k, label, unit in
                          [('fallen', '倒伏', '株'), ('washout', '冲毁', '公顷')] if a.get(k))
        # Handover instructions are evidence, not a silvicultural goal.
        facts = [row.title, a.get('survey_ref'), damage, a.get('repair_owner'), latest['note']]
        return {'history': ' · '.join(v for v in facts if v)[:600]}
    if (code, target) == ('pest', 'pest'):
        return {'stand': a.get('stand', '')}
    return {}


def _origin(db, p, app, row, record):
    if not record or not record.origin_id:
        return None
    source = db.execute(_rows(db, row.workspace_id, row.app_id).where(
        Record.task_id == record.origin_id, Record.root_id == record.root_id,
        IndustryTask.subject == row.subject)).first()
    if not source:
        return None
    rec, parent = source
    pinned = _allowed(db, p, {app['release_id']:app}, parent)
    if pinned:
        return rec, parent, pinned


def inherited(db, p, app, row):
    """Read at point of use. Only reviewed outcomes can be used for an agent step."""
    if not code_of(app, row.business_key):
        return None
    origin = _origin(db, p, app, row, _record(db, row))
    if not origin:
        return None
    rec, source, original = origin
    last = _last(rec)
    if not _valid(last):
        return None
    code = code_of(original, source.business_key)
    target = code_of(app, row.business_key)
    # A parent title and work assignment are context. Neither establishes
    # the approval identifier or its surveyed boundary.
    plan = None
    if (code, target) == ('tending', 'planting'):
        plan = dict(title=source.title, assignment=_answers(source).get('assignment', '')[:600],
                    revised=len(rec.revisions)>1)
    return dict(id=source.id, note=last['note'], date=last['at'][:10], token=_digest(rec),
                answers=_carry(code, target, source, last), source_plan=plan)



def attach(db, p, app, row, result):
    code = code_of(app, row.business_key)
    if not code or app.get('execution') != 'agents':
        return
    record = _record(db, row)
    business = next(b for b in app['businesses'] if b['key'] == row.business_key)
    follow = list(business['sheet']['follow_up'])
    if code == 'storm' and 'tending' not in follow:
        follow.insert(0, 'tending')
    if code == 'wildlife':
        follow = ['wildlife']
    versions = {app['release_id']: app}
    cards = []
    if record:
        related = _rows(db, row.workspace_id, row.app_id).where(
            Record.root_id == record.root_id, IndustryTask.id != row.id,
            IndustryTask.subject == row.subject).order_by(IndustryTask.created_at.desc())
        for rec, other in db.execute(related):
            pinned = _allowed(db, p, versions, other)
            if pinned:
                card = _card(rec, other, pinned)
                card['origin'] = other.id == record.origin_id
                cards.append(card)
    current = _last(record)
    follow = [t for t in follow if (code, t) not in _HANDOFF or
              (_valid(current) and _pair_allowed(row, code, t) and not any(
                  c['code'] == t and not c['completed'] for c in cards))]
    basis = inherited(db, p, app, row) if row.status != 'completed' else None
    result['object_record'] = dict(
        editable=_editable(row, p), current=current, valid=_valid(current), facts=_facts(row, business),
        revisions=record.revisions if record else [], related=cards, follow=follow,
        suggested=(basis or {}).get('answers', {}), origin_token=(basis or {}).get('token'),
        **({'source_plan': basis['source_plan']} if basis and basis.get('source_plan') else {}))


class Lookup(Contract):
    subject: str = Field(min_length=1, max_length=300, pattern=r'^[^\x00]+$')


@router.post('/objects')
def find_objects(app_id: str, p: P, db: DB, response: Response, body: Lookup):
    response.headers['Cache-Control'] = 'no-store'
    app = load_app(db, p, app_id)
    versions = {app['release_id']: app}
    by_object = {}
    query = _rows(db, p.workspace_id, app_id).where(
        IndustryTask.status == 'completed', IndustryTask.subject == body.subject.strip()
    ).order_by(IndustryTask.completed_at.desc(), IndustryTask.id)
    for record, row in db.execute(query):
        if not _valid(_last(record)):
            continue
        pinned = _allowed(db, p, versions, row)
        if not pinned:
            continue
        previous = by_object.get(record.root_id)
        timestamp = datetime.fromisoformat(_last(record)['at'])
        if previous is None or previous[0] < timestamp:
            by_object[record.root_id] = timestamp, _card(record, row, pinned)
    return dict(items=[item for _, item in sorted(by_object.values(), key=lambda v: v[0], reverse=True)])


class Review(Contract):
    request_id: UUID
    version: int = Field(strict=True, ge=0)
    note: str = Field(min_length=1, max_length=1200, pattern=r'^[^\x00]+$')
    reason: str = Field(min_length=1, max_length=600, pattern=r'^[^\x00]+$')
    until: date
    withdrawn: bool = Field(strict=True)


@router.post('/tasks/{task_id}/object-review')
def review(app_id: str, task_id: str, body: Review, p: P, db: DB, response: Response):
    from .industry_tasks import _one
    response.headers['Cache-Control'] = 'no-store'
    app = load_task_app(db, p, app_id, task_id, for_write=True)
    row = _one(db, app, p, task_id, lock=True)
    if not _editable(row, p) or not code_of(app, row.business_key) or app.get('execution') != 'agents':
        raise HTTPException(403, '请由归档人或管理员复核已归档任务。')
    nonce = str(body.request_id)
    signature = digest({'object_review': task_id, 'payload': body.model_dump(mode='json')})
    prior = db.scalar(select(IndustryTaskRequest).filter_by(
        app_id=app_id, workspace_id=p.workspace_id, request_id=nonce))
    if prior:
        if prior.actor_id != p.user_id or prior.task_id != task_id or prior.request_hash != signature:
            raise HTTPException(409, '请重新读取档案。')
    else:
        record = _record(db, row) or _new(db, row)
        if len(record.revisions) != body.version:
            raise HTTPException(409, '核验结论已更新，请刷新后核对。')
        if not body.reason.strip() or not body.note.strip():
            raise HTTPException(422, '请填写本次结论和核验依据。')
        stamp = now().astimezone(_CHINA)
        if not body.withdrawn and body.until < stamp.date():
            raise HTTPException(422, '请重新核对有效期。')
        role = row.history[-1]['role'] if row.history[-1].get('user_id') == p.user_id else '工作区管理员'
        record.revisions = [*record.revisions, dict(note=body.note.strip(), role=role,
            reason=body.reason.strip(), until=body.until.isoformat(), at=stamp.isoformat(),
            withdrawn=body.withdrawn)]
        db.add(IndustryTaskRequest(workspace_id=p.workspace_id, app_id=app_id, task_id=task_id,
            actor_id=p.user_id, request_id=nonce, request_hash=signature))
        audit(db, p, 'industry.object.reviewed', task_id, dict(app_id=app_id, release_id=row.release_id,
              revision=len(record.revisions), withdrawn=body.withdrawn, signature=signature))
        db.flush()
    result = {}
    attach(db, p, app, row, result)
    db.commit()
    return result['object_record']



def verify_origin(db, p, app, row, token, *, worker=False):
    if not code_of(app, row.business_key):
        return
    record = _record(db, row)
    if not record or not record.origin_id:
        return
    origin = _origin(db, p, app, row, record)
    if not origin:
        if token or db.scalar(select(Record.id).filter_by(workspace_id=p.workspace_id,
                app_id=app['id'], task_id=record.origin_id)):
            raise HTTPException(409, '无法核对来源档案，请重新读取。')
        return
    rec, source, pinned = origin
    pair = (code_of(pinned, source.business_key), code_of(app, row.business_key))
    if pair in _HANDOFF and not _valid(_last(rec)):
        raise HTTPException(409, '来源结论已撤回或到期，请先复核原任务。')
    if (token or (not worker and pair in _HANDOFF and len(rec.revisions) > 1)) and token != _digest(rec):
        raise HTTPException(409, '来源档案已更新，请刷新任务并重新核对。')
    return _digest(rec) if _valid(_last(rec)) else None


def previous_note(db, past):
    record = _record(db, past)
    last = _last(record)
    if last:
        return last['note'] if _valid(last) else ''
    return past.history[-1].get('note', '')

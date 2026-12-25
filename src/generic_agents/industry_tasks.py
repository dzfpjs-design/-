"""Application task inbox, human decisions and durable agent handoffs."""
from datetime import timezone
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import Field
from sqlalchemy import select, tuple_

from .contracts import Contract, digest
from .db import session
from .industry_alert_display import DisplayReceipt, offer_displays, record_display
from .industry_camera_reports import CameraReport, frame, receive
from .fire_neighbor_review import NeighborReview, access as neighbor_access
from .fire_camera_pairs import CameraComparison, compare
from .fire_before_alarm import Impression, impressions
from .fire_area_dispatch import AreaRequest, dispatch as dispatch_area, photo_response, reference_photo
from . import fire_joint_dispatch as joint
from .industry_incidents import (alert_details, alert_view, correlate, is_smoke, linked_report, pending_alerts,
                                 record_report)
from .industry_preview import load_app, load_task_app
from . import industry_objects as objects
from .industry_automation import IndustryWork, describe_work, enqueue, gate, is_agent
from .industry_sheets import _query, Answers, prepare_sheet, record_answers, sheet_view, store_sheet, submitted
from .industry_coordination import _create_coordination, _record, classify, coordinated_view
from .industry_task_models import IndustryTask, IndustryTaskRequest
from .models import now
from .security import Principal, authenticated
from .services import audit
from .setup_trial import _edges

P = Annotated[Principal, Depends(authenticated)]
DB = Annotated[object, Depends(session)]
router = APIRouter(prefix='/api/industry-apps')
_TEXT = r'^[^\x00]*$'
_STALE = '任务进度已更新，请重新读取后再处理。'


class NewIndustryTask(Contract):
    release_id: UUID | None = None
    parent_id: UUID | None = None
    object_ref: UUID | None = None
    request_id: UUID
    business_key: str = Field(min_length=1, max_length=40, pattern=_TEXT)
    title: str = Field(min_length=1, max_length=300, pattern=_TEXT)
    subject: str = Field(min_length=1, max_length=300, pattern=_TEXT)
    description: str = Field(default='', max_length=5000, pattern=_TEXT)
    urgent: bool = Field(default=False, strict=True)
    coordinated: bool = Field(default=False, strict=True)


class IndustryStep(Contract):
    fire_action: Literal['recheck', 'respond', 'exclude', 'finish'] | None = None
    continue_field: bool = Field(default=False, strict=True)
    comparison_revision: int | None = Field(default=None, strict=True, ge=1)
    origin_token: str | None = Field(default=None, pattern=r'^[0-9a-f]{64}$')
    evidence_token: str | None = Field(default=None, pattern=r'^[0-9a-f]{64}$')
    answers: Answers = Field(default_factory=dict, max_length=16)
    request_id: UUID
    version: int = Field(strict=True, ge=1, le=2147483647)
    step_id: str = Field(min_length=1, max_length=256, pattern=_TEXT)
    action: Literal['accept', 'save', 'advance', 'retry', 'return']
    note: str = Field(default='', max_length=5000, pattern=_TEXT)
    condition_met: bool | None = Field(default=None, strict=True)
    findings: dict[Literal['camera', 'sensor', 'satellite', 'field'], Literal['alarm', 'clear', 'unknown']] = Field(default_factory=dict)
    attachment_ids: list[UUID] = Field(default_factory=list, max_length=4)


def _business(app, key):
    business = next((b for b in app['businesses'] if b['key'] == key), None)
    if not business or not business['steps']:
        raise HTTPException(409, '当前应用中找不到这项业务，请重新选择。')
    return business


def _responsible(app, step):
    if is_agent(app, step) and not step.get('support_role'):
        return {'user_id': app['supervisor_id']}
    return app['roles'].get(step.get('support_role', step['role']))


def _current(app, task):
    steps = _business(app, task.business_key)['steps']
    step = next((s for s in steps if s['id'] == task.current_step_id), None)
    actor = step and _responsible(app, step)
    if not actor or task.accepted_by and actor['user_id'] != task.accepted_by:
        raise HTTPException(409, '当前步骤与岗位不一致，请核对原流程。')
    return steps, step, actor


def _stamp(value):
    # PostgreSQL reloads a timestamp in the session's timezone. Keep idempotent
    # replies and the acceptance timestamp in the final receipt byte-stable.
    return value.astimezone(timezone.utc).isoformat() if value else None


def _return_target(app, row, step):
    """An independent reviewer can reopen only the actual adjoining signed step.

    A human correction must never replay a queued job, dispatch, or booking.
    Its only forward destination is the reviewer who requested it.
    """
    if (app.get('execution') != 'agents' or not step.get('independent_review')
            or row.status != 'in_progress' or not row.history):
        return None
    business = _business(app, row.business_key)
    if business.get('sheet') or row.business_key in app['coordination']:
        return None
    signed = row.history[-1]
    if (signed.get('agent') or signed.get('returned_to') or not signed.get('user_id')
            or signed['user_id'] == row.accepted_by):
        return None
    previous = next((s for s in business['steps'] if s['id'] == signed['step_id']), None)
    if (not previous or is_agent(app, previous) or previous.get('independent_review')
            # A replacement signs under the original role, never as the previous signer.
            or previous['role'] != signed.get('role')
            or _responsible(app, previous)['user_id'] == row.accepted_by
            or _edges(business['steps']).get((previous['id'], signed.get('condition_met'))) != step['id']):
        return None
    return previous


def _view(db, app, p, row, *, notices=None, links=None):
    step, actor = _current(app, row)[1:] if row.status != 'completed' else (None, None)
    can_handle = actor is not None and actor['user_id'] == p.user_id
    private = can_handle and row.accepted_by == p.user_id
    result = dict(id=row.id, version=row.version, business_key=row.business_key, title=row.title,
                release_id=row.release_id, release_number=app.get('release_number', 1),
                business_name=_business(app, row.business_key)['name'],
                current_step_name=step['name'] if step else '已归档',
                owner_name=actor.get('username', step['agent']) if actor else '',
                subject=row.subject, description=row.description, urgent=row.urgent, status=row.status,
                current_step_id=row.current_step_id, accepted_at=_stamp(row.accepted_at), created_at=_stamp(row.created_at),
                can_handle=can_handle, note=row.note if private else '',
                condition_met=row.condition_met if private else None,
                attachment_ids=row.attachment_ids if private else [],
                due_at=submitted(row).get('due_at'), history=[{k: v for k, v in step.items() if k not in ('user_id','issued_basis','review_basis')} for step in row.history])
    from .industry_flight import aircraft_review
    if review := aircraft_review(db, p, app, row):
        result['aircraft_review'] = review
    if alert := alert_view(db, app, row, step, notices=notices, show_hints=p.role == 'admin'):
        result['alert'] = alert
    if private and (target := _return_target(app, row, step)):
        result['return_to'] = {'name': target['name'], 'role': target['role']}
    if row.urgent:
        if links is None:
            links = joint.groups(db, p.workspace_id, app['id'], [row.id])
        joint.describe(db, p, app, row, _current, result, links)
    return describe_work(db, app, p, row, result)


def _scoped(app, p):
    return select(IndustryTask).where(IndustryTask.workspace_id == p.workspace_id,
                                      IndustryTask.app_id == app['id'],
                                      IndustryTask.release_id == app['release_id'])


def _one(db, app, p, task_id, *, lock=False):
    query = _scoped(app, p).where(IndustryTask.id == task_id)
    row = db.scalar(query.with_for_update() if lock else query)
    if row is None:
        raise HTTPException(404, '当前应用没有这项任务。')
    objects.guard(app, p, row.business_key)
    return row


def _advance(db, p, app, row, body):
    if row.urgent:
        joint.guard(db, row)
    if row.status == 'completed':
        raise HTTPException(409, '任务已归档，不能再次处理。')
    steps, step, actor = _current(app, row)
    if actor['user_id'] != p.user_id and not (p.role == 'admin' and body.action == 'retry'):
        raise HTTPException(403, '请由当前步骤的负责人办理。')
    if row.version != body.version or step['id'] != body.step_id:
        raise HTTPException(409, _STALE)
    stage = app.get('coordination', {}).get(row.business_key, {}).get(step['id'])
    from .industry_fire import integrated, transition
    fire = integrated(app, row)
    if body.fire_action and not (fire and body.action == 'advance' and stage == 'decide'):
        raise HTTPException(422, '请在火情核验的处置环节选择后续安排。')
    if body.continue_field and (body.action != 'advance' or stage != 'dispatch'):
        raise HTTPException(422, '请在安排核查时选择人员先行。')
    reviewing = fire and stage == 'field' and row.history and row.history[-1].get('fire_action') == 'recheck'
    if body.evidence_token and (body.action != 'advance' or not (stage == 'decide' or reviewing)):
        raise HTTPException(422, '请在处置决定时核对证据。')
    if body.action == 'advance':
        origin = objects.verify_origin(db, p, app, row, body.origin_token)
    work = gate(db, app, p, row, body, step, actor)
    if body.action == 'retry':
        return

    if step.get('independent_review'):
        last_signer = next((entry.get('user_id') for entry in reversed(row.history)
                            if entry.get('agent', '人工确认') == '人工确认'), None)
        if not last_signer or last_signer == p.user_id:
            raise HTTPException(403, '请由另一位审核人办理。')
    if body.action == 'accept':
        if row.status != 'pending':
            raise HTTPException(409, '当前步骤已签收，请重新读取。')
        if body.note or body.condition_met is not None or body.attachment_ids or body.findings or body.answers:
            raise HTTPException(422, '请先签收，再填写结果或上传附件。')
        row.status, row.accepted_by, row.accepted_at = 'in_progress', p.user_id, now()
        if work and work.supplied.get('by') == p.user_id:
            # A subsequent validation may ask for more than the initial request.
            # Restore only this signer's input; retain prior signed revisions.
            prior = work.supplied
            row.note, row.condition_met = prior['note'], prior['condition_met']
            row.attachment_ids = list(prior['attachment_ids'])
            if prior.get('answers'):
                draft = dict(prior['answers'])
                if prior.get('origin_token'):
                    draft['_basis'] = {'origin_token': prior['origin_token']}
                db.scalar(_query(row)).draft = draft
            if prior.get('findings'):
                _record(db,row).draft = dict(prior['findings'])
        return

    if row.status != 'in_progress' or row.accepted_by != p.user_id:
        raise HTTPException(409, '请先签收当前步骤。')
    if body.action == 'return':
        target = _return_target(app, row, step)
        if not target:
            raise HTTPException(409, '当前步骤不能退回，请核对办理记录。')
        if not body.note.strip():
            raise HTTPException(422, '请填写需要补充的资料和原因。')
        if row.attachment_ids or body.attachment_ids:
            raise HTTPException(422, '请先处理审核草稿中的照片，保存后再退回。')
        if (body.condition_met is not None or row.condition_met is not None
                or body.findings or body.answers):
            raise HTTPException(422, '请先清空审核结果并保存，再退回补证。')
        row.history = [*row.history, dict(step_id=step['id'], role=step['role'],
            user_id=row.accepted_by, username=actor['username'], accepted_at=_stamp(row.accepted_at),
            completed_at=_stamp(now()), returned_to=target['id'], note=body.note,
            condition_met=None, attachment_ids=[])]
        row.current_step_id, row.status = target['id'], 'pending'
        row.accepted_by = row.accepted_at = None
        row.note = ''
        return
    decision = None
    if body.action == 'advance' and stage == 'decide':
        from .industry_incident_evidence import verify_decision
        decision = verify_decision(db, p, app, row, body)
    # Omitting a draft field keeps it. Explicit empty values clear it.
    supplied = body.model_fields_set
    note = body.note if 'note' in supplied else row.note
    choice = body.condition_met if 'condition_met' in supplied else row.condition_met
    files = [str(v) for v in body.attachment_ids] if 'attachment_ids' in supplied else row.attachment_ids
    if step.get('photo_required') and body.action != 'save' and not files:
        raise HTTPException(422, '请先上传现场照片。')
    if len(set(files)) != len(files):
        raise HTTPException(422, '请勿重复添加同一附件。')
    if files:
        from .industry_files import validate_attachments
        validate_attachments(db, p, app['id'], row, step['id'], files)
    edges = _edges(steps)
    key = (step['id'], choice)
    if choice is not None and key not in edges:
        raise HTTPException(422, '当前步骤无需选择分支。')
    report = classify(db, p, app, row, body)
    report.update(record_answers(db, app, row, body))
    if body.action == 'advance' and objects.code_of(app, row.business_key) == 'patrol' and step == steps[2]:
        from .industry_permits import verify_comparison
        verify_comparison(db, p, app, row, body.comparison_revision, report.get('answers'))
        if body.comparison_revision is not None:
            report['comparison_revision'] = body.comparison_revision
    if body.action == 'save':
        row.note, row.condition_met, row.attachment_ids = note, choice, files
        return
    if not note.strip() and not (work and (report.get('answers') or report.get('findings') or choice is not None)):
        raise HTTPException(422, '请填写本步处理结果。')
    if key not in edges:
        raise HTTPException(422, '请判断当前步骤的条件是否满足。')
    destination = edges[key]
    last = row.history[-1] if row.history else {}
    if last.get('returned_to') == step['id']:
        if destination != last['step_id']:
            raise HTTPException(422, '补证后须交回原审核人，请核对分支。')
    elif (destination and any(item['step_id'] == destination for item in row.history)
          and not (fire and stage == 'field' and last.get('fire_action') == 'recheck')):
        raise HTTPException(409, '无法重复进入已提交的步骤，请核对流程。')
    if work:
        # Supplementary facts are a signed input, never an agent's decision.
        earlier = work.supplied.get('previous', [])
        if work.supplied:
            earlier = [*earlier, {k:v for k,v in work.supplied.items() if k!='previous'}]
        work.supplied = dict(previous=earlier, by=p.user_id, submitted_at=_stamp(now()), note=note, condition_met=choice,
                             attachment_ids=files, **report)
        if origin:
            work.supplied = {**work.supplied, 'origin_token': origin}
        work.state, work.waiting = 'queued', {}
        row.accepted_by = row.accepted_at = None
        row.note, row.condition_met, row.attachment_ids, row.status = '', None, [], 'pending'
        return
    if fire and (stage == 'decide' or (stage == 'field' and last.get('fire_action') == 'recheck')):
        destination = transition(db, p, app, row, body, stage, report, decision)
    finished = now()
    row.history = [*row.history, dict(step_id=step['id'], role=step['role'], user_id=row.accepted_by,
                                      username=actor['username'], accepted_at=_stamp(row.accepted_at),
                                      completed_at=_stamp(finished), note=note, condition_met=choice,
                                      attachment_ids=files, **report)]
    row.current_step_id = destination
    if body.fire_action == 'respond':
        row.note, row.condition_met, row.attachment_ids = '', None, []
        return
    row.accepted_by = row.accepted_at = None
    row.note, row.condition_met, row.attachment_ids = '', None, []
    row.status = 'pending' if destination else 'completed'
    if not destination:
        row.completed_at = finished
        objects.archive(db, app, row)


def _write(db, p, app_id, body, task_id=None, *, hint=None, camera_reading=None, area=None, area_signature=None):
    # load_app locks the instance before validating the frozen version, original
    # material and members. Every command in this app takes that lock first.
    if task_id is not None:
        app = load_task_app(db, p, app_id, task_id, for_write=True, task_only=body.action != 'retry')
    else:
        app = load_app(db, p, app_id, for_write=True, task_business=body.business_key)
    request_id = str(body.request_id)
    signature = area_signature if area else digest({'task_id': task_id, 'body': body.model_dump(mode='json', exclude_unset=True),
                        **({'hint': hint} if hint else {})})
    receipt = db.scalar(select(IndustryTaskRequest).where(
        IndustryTaskRequest.workspace_id == p.workspace_id,
        IndustryTaskRequest.app_id == app_id, IndustryTaskRequest.request_id == request_id))
    if receipt:
        if receipt.actor_id != p.user_id or receipt.request_hash != signature:
            raise HTTPException(409, '此请求已用于其他操作，请重新读取任务。')
        # Return current actor-scoped state, never replay an old private draft.
        original = app if task_id is not None else load_task_app(db, p, app_id, receipt.task_id)
        saved = _one(db, original, p, receipt.task_id)
        result = _view(db, original, p, saved)
        if task_id is None and is_smoke(original, saved.business_key) and linked_report(db, saved, request_id):
            result['report_added'] = True
        return result
    if task_id is None:
        if (body.release_id is not None or app.get('has_history')) and str(body.release_id) != app['release_id']:
            raise HTTPException(409, '应用已更新，请重新核对业务后再创建任务。')
        if not body.title.strip() or not body.subject.strip():
            raise HTTPException(422, '请填写任务名称和办理对象。')
        steps = _business(app, body.business_key)['steps']
        objects.guard(app, p, body.business_key)
        _edges(steps)
        row = IndustryTask(workspace_id=p.workspace_id, app_id=app_id, release_id=app['release_id'],
                           business_key=body.business_key, created_by=p.user_id, title=body.title.strip(),
                           subject=body.subject.strip(), description=body.description, urgent=body.urgent,
                           current_step_id=steps[0]['id'])
        # A referral must be authorized even if this becomes a supplementary report.
        prepared = prepare_sheet(db, p, app, row, body.parent_id, reference=body.object_ref)
        if body.parent_id and objects.code_of(app, body.business_key) == 'response':
            from .industry_fire import integrated, responses
            parent = db.get(IndustryTask, str(body.parent_id))
            original = load_task_app(db, p, app_id, parent.id)
            if integrated(original, parent):
                stage = original['coordination'][parent.business_key].get(parent.current_step_id)
                if stage == 'decide' or any(c.status != 'completed' for c in responses(db, p, original, parent)):
                    raise HTTPException(409, '请回到原警情查看应急处置或选择下一步。')
        if area:
            # A signed referral is deliberately independent of the parent.
            match = None
        elif hint:
            from .fire_hint_reporting import referral_match
            match = referral_match(db, p, app, body.business_key, camera_reading, hint)
        else:
            match = correlate(db, p, app, body.business_key, body.subject,
                              origin=body.parent_id or body.object_ref)
        if match:
            row, app = match
            action = 'report_linked'
        else:
            db.add(row)
            db.flush()
            store_sheet(db, row, prepared)
            if body.coordinated or (app.get('execution')=='agents' and body.business_key in app['coordination']):
                _create_coordination(db, app, row)
            action = 'create'
        if is_smoke(app, body.business_key):
            record_report(db, p, row, body, linked=bool(match), hint=hint, area=area)
            if area:
                audit(db,p,'industry.area.dispatched',row.id,dict(app_id=app_id,release_id=row.release_id,
                      parent=area['task_id'],number=area['number'],request_id=request_id,source=digest(area)))
    else:
        row = _one(db, app, p, task_id, lock=True)
        _advance(db, p, app, row, body)
        row.version += 1
        action = body.action
    db.flush()
    if action != 'report_linked':
        enqueue(db, app, row)
    db.add(IndustryTaskRequest(workspace_id=p.workspace_id, app_id=app_id, task_id=row.id,
                               actor_id=p.user_id, request_id=request_id, request_hash=signature))
    audit(db, p, 'industry.task.' + action, row.id,
          {'app_id': app_id, 'release_id': row.release_id, 'request_id': request_id,
           'version': row.version, 'status': row.status})
    result = _view(db, app, p, row)
    if action == 'report_linked':
        result['report_added'] = True
    db.commit()
    return result


@router.get('/{app_id}/tasks')
def tasks(app_id: str, p: P, db: DB, response: Response,
          business_key: Annotated[str | None, Query(min_length=1, max_length=40, pattern=_TEXT)] = None,
          bucket: Literal['all', 'mine', 'open', 'completed'] = 'all',
          offset: Annotated[int, Query(ge=0, le=2147483647)] = 0,
          limit: Annotated[int, Query(ge=1, le=50)] = 20):
    response.headers['Cache-Control'] = 'no-store'
    app = load_app(db, p, app_id)
    query = select(IndustryTask).where(IndustryTask.workspace_id == p.workspace_id,
                                       IndustryTask.app_id == app_id)
    closed = IndustryTask.status == 'completed'
    if business_key is not None:
        query = query.where(IndustryTask.business_key == business_key)
    if bucket in ('open', 'mine'):
        query = query.where(joint.independent())
    if bucket != 'all':
        query = query.where(closed if bucket == 'completed' else ~closed)
    # Filter authorization *before* pagination. A workflow may reuse the
    # same key and step id across releases with different assignments.
    versions = {app['release_id']: app}
    if app.get('has_history'):
        ids = query.with_only_columns(IndustryTask.release_id).distinct()
        for release_id in db.scalars(ids):
            if release_id not in versions:
                try:
                    versions[release_id] = load_app(db, p, app_id, release_id=release_id)
                except HTTPException as error:
                    if error.status_code != 404:
                        raise
    query = query.where(IndustryTask.release_id.in_(versions.keys()))
    hidden = [(rid, biz['key']) for rid, pinned in versions.items() for biz in pinned['businesses']
              if not objects.visible(pinned, p, biz['key'])]
    if hidden:
        query = query.where(tuple_(IndustryTask.release_id, IndustryTask.business_key).not_in(hidden))
    if bucket == 'mine':
        assigned = [(rid, b['key'], s['id']) for rid, pinned in versions.items()
                    for b in pinned['businesses'] for s in b['steps']
                    if _responsible(pinned, s)['user_id'] == p.user_id]
        query = query.where(tuple_(IndustryTask.release_id, IndustryTask.business_key,
                                   IndustryTask.current_step_id).in_(assigned))
        if app.get('execution') == 'agents':
            query = query.where(~select(IndustryWork.id).where(
                IndustryWork.task_id == IndustryTask.id, IndustryWork.step_id == IndustryTask.current_step_id,
                IndustryWork.state.not_in(['failed','needs_input'])).exists())
    rows = db.scalars(query.order_by(
        closed, (IndustryTask.urgent & ~closed).desc(),
        (IndustryTask.urgent & (IndustryTask.status == 'pending')).desc(),
        IndustryTask.completed_at.desc().nulls_last(), IndustryTask.created_at, IndustryTask.id
    ).offset(offset).limit(limit + 1)).all()
    smoke_ids = [r.id for r in rows[:limit] if is_smoke(versions[r.release_id], r.business_key)]
    notices = alert_details(db, p.workspace_id, app_id, smoke_ids)
    links = joint.groups(db, p.workspace_id, app_id, smoke_ids)
    return {'items': [_view(db, versions[r.release_id], p, r, notices=notices, links=links) for r in rows[:limit]],
            'has_more': len(rows) > limit}


@router.get('/{app_id}/alerts')
def alerts(app_id: str, p: P, db: DB, response: Response, offset: Annotated[int, Query(ge=0)] = 0):
    response.headers['Cache-Control'] = 'no-store'
    app = load_app(db, p, app_id)
    feed, allowed = pending_alerts(db, p, app, _responsible, offset)
    return offer_displays(db, p, app, feed, allowed)


@router.post('/{app_id}/alerts/shown')
def alert_shown(app_id: UUID, body: DisplayReceipt, p: P, db: DB, response: Response):
    response.headers['Cache-Control'] = 'no-store'
    return record_display(db, p, str(app_id), body, _current)


@router.post('/{app_id}/tasks')
def create(app_id: str, body: NewIndustryTask, p: P, db: DB, response: Response):
    response.headers['Cache-Control'] = 'no-store'
    return _write(db, p, app_id, body)


@router.get('/{app_id}/tasks/{task_id}')
def detail(app_id: str, task_id: str, p: P, db: DB, response: Response):
    response.headers['Cache-Control'] = 'no-store'
    app = load_task_app(db, p, app_id, task_id)
    row = _one(db, app, p, task_id)
    result = coordinated_view(db, p, app, row, _view(db, app, p, row))
    if app.get('has_history'):
        result['task_app'] = app
    if app.get('execution') == 'agents' and result['can_handle'] and row.accepted_by == p.user_id and row.status == 'in_progress':
        result['draft_cache'] = True
    from .industry_incident_evidence import attach_evidence
    result = sheet_view(db, app, p, row, result)
    objects.attach(db, p, app, row, result)
    return attach_evidence(db, p, app, row, result)


@router.post('/{app_id}/camera-reports', status_code=201)
def receive_camera(app_id: UUID, body: CameraReport, p: P, db: DB):
    return receive(db, p, str(app_id), body)


@router.get('/{app_id}/tasks/{task_id}/reports/{frame_id}/photo')
def report_photo(app_id: str, task_id: UUID, frame_id: UUID, db: DB, p: P):
    from .fire_hint_reporting import evidence
    from .services import require
    require(p, 'admin')
    app = load_task_app(db, p, app_id, str(task_id))
    row = _one(db, app, p, str(task_id))
    photo, raw = evidence(db, p, row, frame_id)
    return Response(raw, media_type=photo.media_type,
                    headers={'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff'})


@router.get('/{app_id}/tasks/{task_id}/flight-images/{pair_id}/{channel}')
def read_flight_image(app_id: str, task_id: UUID, pair_id: UUID, channel: str, p: P, db: DB):
    from .fire_aircraft_pair import photograph
    app = load_task_app(db, p, app_id, str(task_id))
    return photograph(db, p, app, _one(db, app, p, str(task_id)), str(pair_id), channel)


@router.get('/{app_id}/tasks/{task_id}/infrared/{observation_id}')
def incident_infrared(app_id: str, task_id: UUID, observation_id: UUID, p: P, db: DB, response: Response):
    from .fire_incident_infrared import images
    response.headers['Cache-Control'] = 'private, no-store'
    return images(db, p, app_id, str(task_id), str(observation_id))


@router.post('/{app_id}/tasks/{task_id}/area-dispatch')
def dispatch_location(app_id: str, task_id: UUID, body: AreaRequest, p: P, db: DB, response: Response):
    response.headers['Cache-Control']='no-store'
    return dispatch_area(db,p,app_id,str(task_id),body)


@router.get('/{app_id}/tasks/{task_id}/area-photo')
def area_photo(app_id: str, task_id: UUID, p: P, db: DB):
    app = load_task_app(db,p,app_id,str(task_id))
    return photo_response(db,p,app,_one(db,app,p,str(task_id)))


@router.get('/{app_id}/tasks/{task_id}/area-reference/{frame_id}/{number}/{reference_id}')
def area_reference(app_id: str, task_id: UUID, frame_id: UUID, number: int, reference_id: UUID, p: P, db: DB):
    app = load_task_app(db,p,app_id,str(task_id))
    return reference_photo(db,p,app,_one(db,app,p,str(task_id)),str(frame_id),number,str(reference_id))


@router.get('/{app_id}/tasks/{task_id}/frames/{observation_id}')
def read_camera(app_id: str, task_id: str, observation_id: UUID, p: P, db: DB):
    app = load_task_app(db, p, app_id, task_id)
    return frame(db, p, app, _one(db, app, p, task_id), str(observation_id))


@router.get('/{app_id}/tasks/{task_id}/frames/{observation_id}/history')
def alarm_background(app_id: str,task_id: UUID,observation_id: UUID,p: P,db: DB,response: Response):
    from .fire_hint_history import alarm_history
    response.headers['Cache-Control']='private, no-store'
    app = load_task_app(db,p,app_id,str(task_id))
    return alarm_history(db,p,app,_one(db,app,p,str(task_id)),str(observation_id))


@router.get('/{app_id}/tasks/{task_id}/frames/{observation_id}/history/{image}')
def alarm_background_image(app_id: str,task_id: UUID,observation_id: UUID,image: str,p: P,db: DB):
    from .fire_hint_history import alarm_history
    if len(image)!=64 or any(c not in '0123456789abcdef' for c in image):
        raise HTTPException(404,'未找到对照画面。')
    app = load_task_app(db,p,app_id,str(task_id))
    raw = alarm_history(db,p,app,_one(db,app,p,str(task_id)),str(observation_id),image)
    return Response(raw,media_type='image/jpeg',headers={'Cache-Control':'private, no-store',
                    'X-Content-Type-Options':'nosniff'})


@router.get('/{app_id}/tasks/{task_id}/frames/{observation_id}/before/{index}')
def read_before_alarm(app_id: str, task_id: UUID, observation_id: UUID, index: int, p: P, db: DB):
    from .fire_before_alarm import original
    app = load_task_app(db, p, app_id, str(task_id))
    return original(db, p, app, _one(db, app, p, str(task_id)), str(observation_id), index)


@router.get('/{app_id}/tasks/{task_id}/frames/{observation_id}/before-notes')
def before_notes(app_id: str, task_id: UUID, observation_id: UUID, p: P, db: DB, response: Response):
    response.headers['Cache-Control'] = 'private, no-store'
    app = load_task_app(db, p, app_id, str(task_id))
    return impressions(db, p, app, _one(db, app, p, str(task_id)), str(observation_id))


@router.post('/{app_id}/tasks/{task_id}/frames/{observation_id}/before-notes')
def update_before_notes(app_id: str, task_id: UUID, observation_id: UUID, body: Impression,
                        p: P, db: DB, response: Response):
    response.headers['Cache-Control'] = 'private, no-store'
    app = load_task_app(db, p, app_id, str(task_id), for_write=True, task_only=True)
    return impressions(db, p, app, _one(db, app, p, str(task_id), lock=True), str(observation_id), body)


@router.get('/{app_id}/tasks/{task_id}/neighbor-views/{view_id}/image')
def neighbor_image(app_id: str, task_id: UUID, view_id: UUID, p: P, db: DB):
    app = load_task_app(db, p, app_id, str(task_id))
    return neighbor_access(db, p, app, _one(db, app, p, str(task_id)), str(view_id), _current)


@router.post('/{app_id}/tasks/{task_id}/neighbor-views/{view_id}')
def neighbor_review(app_id: str, task_id: UUID, view_id: UUID, body: NeighborReview,
                    p: P, db: DB, response: Response):
    response.headers['Cache-Control'] = 'private, no-store'
    app = load_task_app(db, p, app_id, str(task_id), for_write=True, task_only=True)
    return neighbor_access(db, p, app, _one(db, app, p, str(task_id), lock=True), str(view_id), _current, body)


@router.get('/{app_id}/tasks/{task_id}/camera-pairs/{peer_id}')
def camera_comparison(app_id: str, task_id: str, peer_id: UUID, p: P, db: DB, response: Response):
    response.headers['Cache-Control'] = 'private, no-store'
    app = load_task_app(db, p, app_id, task_id)
    return compare(db, p, app, _one(db, app, p, task_id), _one(db, app, p, str(peer_id)), _current)


@router.post('/{app_id}/tasks/{task_id}/camera-pairs/{peer_id}')
def compare_alarms(app_id: str, task_id: str, peer_id: UUID, body: CameraComparison,
                   p: P, db: DB, response: Response):
    response.headers['Cache-Control'] = 'private, no-store'
    app = load_task_app(db, p, app_id, task_id, for_write=True, task_only=True)
    return compare(db, p, app, _one(db, app, p, task_id, lock=True),
                   _one(db, app, p, str(peer_id), lock=True), _current, body)


@router.post('/{app_id}/tasks/{task_id}')
def handle(app_id: str, task_id: str, body: IndustryStep, p: P, db: DB, response: Response):
    response.headers['Cache-Control'] = 'no-store'
    return _write(db, p, app_id, body, task_id)

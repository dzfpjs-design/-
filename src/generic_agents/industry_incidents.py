"""Correlate smoke reports and identify overdue human handoffs in the application.

All writers hold the same DomainInstance row lock as task commands. Notices
do not advance the workflow, sign for a person or invalidate their draft.
"""
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy import select

from .industry_preview import load_app
from .industry_task_models import IndustryIncident, IndustryObjectRecord, IndustryTask
from .models import Membership, User, now
from .services import audit

MERGE_WINDOW = timedelta(minutes=15)
ACK_WINDOW = timedelta(minutes=2)
_LABELS = {'intake': '接警', 'dispatch': '安排核查', 'observe': '核对观测',
           'field': '现场核查', 'collect': '整理证据', 'assess': '综合研判', 'decide': '处置决定'}


def _iso(value):
    return value.astimezone(timezone.utc).isoformat() if value else None


def is_smoke(app, key):
    return (app.get('execution') == 'agents' and key in app.get('coordination', {})
            and any(b['key'] == key and b.get('sheet', {}).get('code') == 'smoke'
                    for b in app['businesses']))


def explicit_roots(db, workspace_id, app_id, task_ids):
    """Take account of origins on later referrals as well as the original sheet."""
    roots = {key: set() for key in task_ids}
    if not roots:
        return roots
    links = {}
    for key, reports in db.execute(select(IndustryIncident.task_id, IndustryIncident.reports).where(
            IndustryIncident.workspace_id == workspace_id, IndustryIncident.task_id.in_(task_ids))):
        links[key] = {r[field] for r in reports for field in ('parent_id', 'object_ref')
                      if r.get(field) and r[field] != key}
    record_ids = set(task_ids).union(*links.values())
    records = db.scalars(select(IndustryObjectRecord).where(
        IndustryObjectRecord.workspace_id == workspace_id, IndustryObjectRecord.app_id == app_id,
        IndustryObjectRecord.task_id.in_(record_ids)))
    by_task = {}
    for record in records:
        by_task[record.task_id] = record.root_id
        if record.task_id in roots and record.origin_id:
            roots[record.task_id].add(record.root_id)
    for key, refs in links.items():
        roots[key].update(by_task.get(ref, ref) for ref in refs)
    return roots


def correlate(db, p, app, key, subject, *, observed_at=None, origin=None):
    """Only an exact object within an open, permitted application lineage."""
    if not is_smoke(app, key):
        return None
    at = now()
    query = select(IndustryTask).where(
        IndustryTask.workspace_id == p.workspace_id, IndustryTask.app_id == app['id'],
        IndustryTask.business_key == key, IndustryTask.status != 'completed',
        IndustryTask.subject == subject.strip(), IndustryTask.created_at >= at - MERGE_WINDOW)
    if not observed_at:
        # A manual request deliberately names the currently published rules.
        query = query.where(IndustryTask.release_id == app['release_id'])
    if observed_at:
        stamp = datetime.fromisoformat(observed_at)
        query = query.where(IndustryTask.created_at.between(stamp - MERGE_WINDOW, stamp + MERGE_WINDOW))
    rows = list(db.scalars(query.order_by(IndustryTask.created_at.desc(), IndustryTask.id).with_for_update()))
    if origin and rows:
        root = db.scalar(select(IndustryObjectRecord.root_id).where(
            IndustryObjectRecord.workspace_id == p.workspace_id, IndustryObjectRecord.app_id == app['id'],
            IndustryObjectRecord.task_id == str(origin))) or str(origin)
        roots = explicit_roots(db, p.workspace_id, app['id'], [r.id for r in rows])
        # Prefer a positive match over a newer unnamed referral. Different
        # explicit dossiers may share a place name but never share a dispatch.
        rows = sorted((r for r in rows if not roots[r.id] or roots[r.id] == {root}),
                      key=lambda r: not roots[r.id])
    for row in rows:
        # Once the field team has reported all clear, renewed smoke needs
        # a fresh intake/acknowledgement, even while review is still open.
        if any(item.get('findings', {}).get('field') == 'clear' for item in row.history):
            continue
        pinned = app
        if row.release_id != app['release_id']:
            try:
                pinned = load_app(db, p, app['id'], release_id=row.release_id, for_write=True)
            except HTTPException as exc:
                if exc.status_code == 404:
                    continue
                raise
        if is_smoke(pinned, key):
            return row, pinned
    return None


def _incident(db, row):
    return db.scalar(select(IndustryIncident).where(
        IndustryIncident.workspace_id == row.workspace_id, IndustryIncident.task_id == row.id))


def _record(db, row):
    entry = _incident(db, row)
    if not entry:
        entry = IndustryIncident(workspace_id=row.workspace_id, task_id=row.id, reports=[], escalations={})
        db.add(entry)
        db.flush()
    return entry


def record_report(db, p, row, body, *, linked):
    entry = _record(db, row)
    # Keep every referral on its own report without replacing the original
    # incident's dossier. Source identifiers never enter the public projection.
    origins = {key: str(value) for key, value in (('parent_id', body.parent_id),
               ('object_ref', body.object_ref)) if value}
    entry.reports = [*entry.reports, dict(at=_iso(now()), actor_id=p.user_id,
                    title=body.title.strip(), note=body.description.strip(),
                    linked=linked, request_id=str(body.request_id), **origins)]
    row.urgent = True


def linked_report(db, row, request_id):
    entry = _incident(db, row)
    return bool(entry and any(r['request_id'] == request_id and r['linked'] for r in entry.reports))


def _visible(reports):
    return [{k: report[k] for k in ('title', 'note', 'at')} for report in reports]


def reports_for(db, row):
    entry = _incident(db, row)
    return _visible(entry.reports) if entry else []


def _started(row):
    return datetime.fromisoformat(row.history[-1]['completed_at']) if row.history else row.created_at


def _waiting(app, row):
    if row.status != 'pending' or not is_smoke(app, row.business_key):
        return False
    return app['coordination'][row.business_key].get(row.current_step_id) in ('intake','dispatch','field','decide')


def _notice_key(row):
    # A field recheck is a new handoff. Keep all earlier escalation receipts.
    count = sum(h.get('fire_action') == 'recheck' for h in row.history)
    return f'{count}/{row.current_step_id}' if count else row.current_step_id


def escalate(db, p, app):
    """Deliver one in-app escalation per overdue handoff, including old releases."""
    at = now()
    due = select(IndustryTask, IndustryIncident).outerjoin(IndustryIncident,
        (IndustryIncident.task_id == IndustryTask.id) & (IndustryIncident.workspace_id == p.workspace_id)
    ).where(IndustryTask.workspace_id == p.workspace_id, IndustryTask.app_id == app['id'],
            IndustryTask.status == 'pending', IndustryTask.urgent.is_(True),
            IndustryTask.created_at <= at - ACK_WINDOW)
    versions = {app['release_id']: app}
    recipients = None
    sent = False
    for row, entry in db.execute(due):
        step = row.current_step_id
        if (entry and _notice_key(row) in entry.escalations) or at < _started(row) + ACK_WINDOW:
            continue
        if row.release_id not in versions:
            versions[row.release_id] = load_app(db, p, app['id'], release_id=row.release_id)
        pinned = versions[row.release_id]
        if not _waiting(pinned, row):
            continue
        if recipients is None:
            recipients = list(db.scalars(select(User.id).join(Membership, User.id == Membership.user_id)
                .where(Membership.workspace_id == p.workspace_id, User.active.is_(True),
                       Membership.role == 'admin').order_by(User.id)))
        if not recipients:
            continue
        record = entry or _record(db, row)
        record.escalations = {**record.escalations, _notice_key(row): dict(at=_iso(at), recipients=recipients, step=step)}
        audit(db, p, 'industry.alert.escalated', row.id, dict(
            app_id=row.app_id, release_id=row.release_id, step_id=step, recipients=recipients,
            due_at=_iso(_started(row)+ACK_WINDOW), delivered_at=_iso(at)))
        sent = True
    return sent


def alert_view(db, app, row, step, *, detail=True, entry=None, notices=None):
    if not is_smoke(app, row.business_key):
        return None
    stages = app['coordination'][row.business_key]
    stage = stages.get(row.current_step_id, 'archived')
    started = _started(row)
    waiting = _waiting(app, row)
    if detail:
        entry = _incident(db, row) if notices is None else notices.get(row.id)
    notices = entry.escalations if entry else {}
    notice = notices.get(_notice_key(row), {})
    history = {stages.get(r['step_id']): r for r in row.history}
    result = dict(stage=stage, role=step['role'] if step else '', waiting=waiting,
        started_at=_iso(started), deadline_at=_iso(started+ACK_WINDOW) if waiting else None,
        escalated=bool(notice), escalated_at=notice.get('at'), recipient_count=len(notice.get('recipients', [])),
        escalated_to='工作区管理员' if notice else None, acknowledged_at=_iso(row.accepted_at),
        reported_at=_iso(row.created_at),
        received_at=history.get('intake', {}).get('accepted_at') or
            (_iso(row.accepted_at) if stage == 'intake' else None),
        dispatched_at=history.get('dispatch', {}).get('completed_at'),
        field_at=history.get('field', {}).get('completed_at'), reports=[], timeline=[])
    if not detail:
        return result
    result['reports'] = _visible(entry.reports) if entry else []
    events = [dict(label='收到警报', at=result['reported_at'], role='')]
    for item in row.history:
        label = _LABELS[stages[item['step_id']]]
        if item.get('accepted_at') and not item.get('agent'):
            events.append(dict(label=label+'签收', at=item['accepted_at'], role=item['role']))
        event = {'recheck':'发起现场复查', 'respond':'转交应急处置', 'finish':'处置完成',
                 'exclude':'复核排除'}.get(item.get('fire_action'), label+'完成')
        events.append(dict(label=event, at=item['completed_at'], role=item['role']))
    if row.accepted_at:
        events.append(dict(label=_LABELS[stage]+'签收', at=_iso(row.accepted_at), role=step['role']))
    for key, notice in notices.items():
        events.append(dict(label=_LABELS[stages[notice.get('step', key)]]+'超时升级', role='工作区管理员', at=notice['at']))
    result['timeline'] = sorted(events, key=lambda e: datetime.fromisoformat(e['at']))
    return result


def pending_alerts(db, p, app, responsible):
    """Read-only delivery. It never consumes a notice or takes over a task."""
    versions = {app['release_id']: app}
    candidates = db.execute(select(IndustryTask, IndustryIncident).outerjoin(IndustryIncident,
        (IndustryIncident.task_id == IndustryTask.id) & (IndustryIncident.workspace_id == p.workspace_id)
    ).where(IndustryTask.workspace_id == p.workspace_id, IndustryTask.app_id == app['id'],
            IndustryTask.status == 'pending', IndustryTask.urgent.is_(True)))
    items = []
    for row, entry in candidates:
        if row.release_id not in versions:
            try:
                versions[row.release_id] = load_app(db, p, app['id'], release_id=row.release_id)
            except HTTPException as exc:
                if exc.status_code != 404:
                    raise
                versions[row.release_id] = None
        pinned = versions[row.release_id]
        if not pinned or not _waiting(pinned, row):
            continue
        business = next(b for b in pinned['businesses'] if b['key'] == row.business_key)
        step = next(s for s in business['steps'] if s['id'] == row.current_step_id)
        can_handle = responsible(pinned, step)['user_id'] == p.user_id
        if not can_handle and p.role != 'admin':
            continue
        items.append(dict(id=row.id, title=row.title, subject=row.subject, version=row.version,
            current_step_name=step['name'], can_handle=can_handle,
            alert=alert_view(db, pinned, row, step, detail=False, entry=entry)))
    items.sort(key=lambda item: (not item['alert']['escalated'], item['alert']['started_at'], item['id']))
    return dict(items=items[:20], total=len(items))

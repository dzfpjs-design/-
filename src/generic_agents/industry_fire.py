"""Follow through a smoke verification using the published emergency and field roles."""
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy import select

from .industry_incidents import is_smoke
from .industry_task_models import IndustryTask


def response_flow(app):
    return next((b for b in app['businesses'] if (b.get('sheet') or {}).get('code') == 'response'), None)


def integrated(app, row):
    return is_smoke(app, row.business_key) and response_flow(app) is not None


def _field(row):
    return next((h for h in reversed(row.history) if h.get('findings', {}).get('field')), None)


def current_app(db, p, app):
    if app.get('active_release_id', app['release_id']) == app['release_id']:
        return app
    from .industry_preview import load_app
    return load_app(db, p, app['id'])


def responses(db, p, app, row):
    from .industry_sheets import IndustrySheet
    from .industry_preview import load_app
    linked = db.scalars(select(IndustryTask).join(IndustrySheet, IndustrySheet.task_id == IndustryTask.id)
        .where(IndustrySheet.workspace_id == row.workspace_id, IndustrySheet.app_id == row.app_id,
               IndustrySheet.parent_id == row.id, IndustryTask.workspace_id == row.workspace_id,
               IndustryTask.app_id == row.app_id, IndustryTask.subject == row.subject)
        .order_by(IndustryTask.created_at, IndustryTask.id))
    # Flow keys and permissions can change between the report and its response.
    versions = {row.release_id: app}
    result = []
    for task in linked:
        if task.release_id not in versions:
            versions[task.release_id] = load_app(db, p, row.app_id, release_id=task.release_id)
        flow = response_flow(versions[task.release_id])
        if flow and flow['key'] == task.business_key:
            result.append(task)
    return result


def revisions(db, p, app, row):
    if not is_smoke(app, row.business_key):
        return {}
    # Coverage already uses this point even in a standalone verification flow.
    # Keep its revision in the evidence receipt on every open smoke incident.
    from .industry_camera import task_point
    place = task_point(db,p,row)
    basis = {}
    if place:
        basis['location'] = place['revision']
    if response_flow(app) is None:
        return basis
    from .fire_fusion import aircraft
    if flight := aircraft(db,p,app,row):
        basis['aircraft'] = flight
    if row.status != 'completed' and app.get('active_release_id', row.release_id) != row.release_id:
        basis['head'] = app['active_release_id']
    # Pin the final result, not every draft or intermediate acknowledgement.
    children = responses(db, p, app, row)
    if children:
        basis['emergency'] = [[c.id, c.completed_at.astimezone(timezone.utc).isoformat() if c.completed_at else None] for c in children]
    return basis


def instruction(db, p, app, row, readings, conflict, changed, basis):
    """Choices are regenerated inside the command transaction and never trusted from the client."""
    from .industry_sheets import submitted
    if not integrated(app, row):
        return None
    token = basis['token']
    stage = app['coordination'][row.business_key].get(row.current_step_id)
    if stage not in ('field', 'decide'):
        return None
    rechecks = [h for h in row.history if h.get('fire_action') == 'recheck']
    if stage == 'field':
        if rechecks and row.history[-1].get('fire_action') == 'recheck':
            return dict(title='请再次到场核查', reason=rechecks[-1]['note'], choices=[],
                        revised=rechecks[-1].get('issued_basis') != token)
        return None

    children = responses(db, p, app, row)
    active = next((c for c in children if c.status != 'completed'), None)
    latest = active or (children[-1] if children else None)
    current = _field(row)
    field = current['findings']['field'] if current else 'unknown'
    signed = datetime.fromisoformat(current['completed_at']) if current else None
    newer = any(r['verdict'] == 'alarm' and
                (not signed or datetime.fromisoformat(r['observed_at']) > signed) for r in readings)
    from .fire_fusion import alarm_report_time, heat_after
    # Use the same authorization and receipt snapshot as the decision token.
    flight = basis['links'].get('aircraft')
    reported = alarm_report_time(flight)
    later_flight = reported and (not signed or reported>signed)
    unknown_flight = flight and (flight['verdict']=='alarm' or flight.get('prior_alarm')) and not reported
    later_hotspot = any(heat_after(r, signed) for r in readings)
    actions = ['recheck']
    available = current_app(db, p, app)
    if not active and available['execution']=='agents' and response_flow(available):
        actions.append('respond')
    if active:
        title, reason = '应急处置中', '跟进现场进展和人员状态，处置结果返回后再复核。'
    elif current and current.get('fire_review') and current.get('review_basis') != token:
        title, reason = '复查后依据有变化', '请根据最新依据核实现场情况。'
    elif later_flight or later_hotspot:
        title, reason = '收到新的异常线索', '无人机回报或卫星热异常尚待现场核对，请再次核查。'
        if later_hotspot and not later_flight and signed:
            reason = '现场反馈后收到卫星热异常，请核对观测时间和位置，再次核查。'
    elif unknown_flight:
        title, reason = '无人机异常时间待核实', '请核对飞行记录和现场核查时间。'
    elif newer:
        title, reason = '现场反馈后又有报警', '核对新报警，重新安排现场核查。'
    elif latest:
        facts = submitted(latest)
        outcome = facts.get('response_action')
        ready = (facts.get('safety') == '已确认安全' and
                 (outcome, facts.get('progress')) in {('排除后留档', '复核已排除'), ('转灾后复查', '已控制待复查')})
        if not ready:
            title, reason = '应急处置仍需跟进', outcome or '请继续核对人员状态和处置结果。'
        elif field == 'clear' and signed >= latest.completed_at:
            title, reason = '处置后已复查', '现场未见异常，核对处置与复查记录后可办结。'
            actions.insert(0, 'finish')
        else:
            title, reason = '请安排处置后复查', '应急处置已有反馈，请现场人员再次确认。'
    elif field == 'alarm':
        title, reason = '现场报告异常', '建议立即转交应急处置，保留核查依据。'
        if 'respond' in actions:
            actions.reverse()
        else:
            reason = '当前版本缺少应急处置业务，请联系值班负责人。'
    elif field == 'unknown':
        title, reason = '现场尚未核实', '请补充核查，或转交应急处置。'
    elif (conflict or changed) and not rechecks:
        title, reason = '请再次核查', '核对变动或有分歧的依据，请现场人员再确认一次。'
    elif not rechecks and not (any(r['verdict'] == 'clear' for r in readings) or any(
            v == 'clear' for h in row.history if h.get('method') != 'observations'
            for k,v in h.get('findings', {}).items() if k in ('camera', 'sensor', 'satellite'))):
        title, reason = '缺少交叉核验', '目前只有现场反馈，请再核查。'
    else:
        title, reason = '现场未见异常', '请核对报警原因，记录排除依据。'
        actions.insert(0, 'exclude')
    return dict(title=title, reason=reason, choices=actions, rounds=len(rechecks),
                response_id=latest.id if latest else None)


def _start_response(db, p, app, row):
    from .industry_automation import enqueue
    from .industry_objects import guard
    from .industry_preview import load_app
    from .industry_sheets import prepare_sheet, store_sheet
    from .services import audit
    flow = response_flow(current_app(db, p, app))
    current = load_app(db, p, app['id'], for_write=True, task_business=flow['key'])
    guard(current, p, flow['key'])
    entry = _field(row)
    if not entry:
        raise HTTPException(409, '未找到现场核查记录，请安排复查。')
    when = datetime.fromisoformat(entry['completed_at']).astimezone(timezone(timedelta(hours=8)))
    # Keep user notes on one line. They must not populate any other fields.
    note = ' '.join(entry['note'].split())[:380]
    finding = {'alarm':'异常', 'unknown':'尚未核实', 'clear':'未见异常'}[entry['findings']['field']]
    description = (f'报告时间：{when:%Y-%m-%dT%H:%M}\n火情核验：待核实\n人员情况：尚不清楚\n'
                   f'现场反馈与来源：现场核查报告{finding}。{note}')
    task = IndustryTask(workspace_id=p.workspace_id, app_id=row.app_id, release_id=current['release_id'],
        created_by=p.user_id, title=('应急处置 · '+row.subject)[:300], urgent=True,
        subject=row.subject, description=description, business_key=flow['key'],
        current_step_id=flow['steps'][0]['id'])
    prepared = prepare_sheet(db, p, current, task, row.id)
    db.add(task)
    db.flush()
    store_sheet(db, task, prepared)
    db.flush()
    enqueue(db, current, task)
    audit(db, p, 'industry.fire.response', task.id, dict(incident_id=row.id, release_id=task.release_id))
    return task.id


def transition(db, p, app, row, body, stage, report, decision):
    """Return the next human step. Never replay the original agent jobs."""
    stages = app['coordination'][row.business_key]
    if stage == 'field' and row.history and row.history[-1].get('fire_action') == 'recheck':
        from .industry_incident_evidence import _check
        report['fire_review'] = True
        token = _check(db, p, app, row)[0]['token']
        if not body.evidence_token or token != body.evidence_token:
            raise HTTPException(409, '复查期间依据已更新，请刷新核对后再提交。')
        report['review_basis'] = token
        return next(k for k,v in stages.items() if v == 'decide')
    action = body.fire_action
    if not decision:
        raise HTTPException(409, '警情已更新，请重新读取。')
    if action not in decision['choices']:
        raise HTTPException(409, '请按当前核查结果选择后续安排。' + decision['reason'])
    report['fire_action'] = action
    if action == 'respond':
        report['response_id'] = _start_response(db, p, app, row)
        return row.current_step_id
    if action == 'recheck':
        report['issued_basis'] = body.evidence_token
        return next(k for k,v in stages.items() if v == 'field')
    return None

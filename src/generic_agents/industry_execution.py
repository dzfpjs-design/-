"""Execute the next authorized agent step. Human signatures and observations are distinct inputs."""
from collections import defaultdict
from datetime import timedelta, timezone
import re

from fastapi import HTTPException
from sqlalchemy import select

from .contracts import digest
from .industry_automation import PRIOR_DAYS, enqueue, is_agent
from .industry_coordination import _record, _summary, describe
from .industry_reasoning import reason
from .industry_sheets import _query, recommendation, submitted
from .industry_task_models import IndustryTask
from .industry_tasks import _business, _current, _stamp
from .models import now
from .services import audit
from .setup_trial import _edges


class InputNeeded(Exception):
    def __init__(self, fields, message='请补充办理资料', *, watch=False):
        self.detail = {'missing':fields, 'message':message, 'watch':watch}


class ModelPending(Exception):
    pass


def _facts(text, fields, all_fields, carried):
    """Only a unique, explicitly labeled fact can fill a field. Never parse instructions or choices."""
    lines = defaultdict(list)
    names = defaultdict(set)
    for f in all_fields:
        names[f['label']].add(f['key'])
    for line in text.splitlines():
        pair = re.split(r'[：:]', line.strip(), 1)
        if len(pair) == 2 and pair[1].strip():
            label, value = (part.strip() for part in pair)
            if len(value) <= 600 or label in carried:
                lines[label].append(value)
    for label, approved in carried.items():
        if len(names[label]) != 1 or (lines[label] and lines[label] != [approved]):
            raise InputNeeded([label], f'请核对“{label}”，任务说明与来源档案不一致或有多条记录。')
        lines[label] = [approved]
    return {f['key']:lines[f['label']][0] for f in fields
            if len(names[f['label']])==1 and len(lines[f['label']])==1}


def _prior(db, row):
    # Only the final signed decision for this subject and workflow. Never a
    # draft, model answer, adjacent parcel, or another application's memory.
    past = db.scalar(select(IndustryTask).where(
        IndustryTask.workspace_id==row.workspace_id, IndustryTask.app_id==row.app_id,
        IndustryTask.release_id==row.release_id, IndustryTask.business_key==row.business_key,
        IndustryTask.subject==row.subject, IndustryTask.status=='completed',
        IndustryTask.completed_at < row.created_at, IndustryTask.id!=row.id,
        IndustryTask.completed_at >= row.created_at-timedelta(days=PRIOR_DAYS)
    ).order_by(IndustryTask.completed_at.desc(), IndustryTask.id).limit(1))
    if not past or not past.history:
        return []
    item = past.history[-1]
    if not item.get('user_id') or item.get('agent') or not item.get('note','').strip():
        return []
    day = past.completed_at.astimezone(timezone(timedelta(hours=8))).date().isoformat()
    from .industry_objects import previous_note
    note = previous_note(db, past)
    return [dict(id=past.id, date=day, note=note)] if note else []


def _observed(observations, supplement):
    by_source = defaultdict(set)
    for item in observations:
        if not item.get('context') and item['source'] in ('camera','sensor','satellite'):
            by_source[item['source']].add(item['verdict'])
    for key, value in supplement.items():
        by_source[key].add(value)
    out = {}
    conflicts = []
    for source, options in by_source.items():
        valid = options - {'unknown'}
        out[source] = next(iter(valid)) if len(valid)==1 else 'unknown'
        if len(valid)>1:
            conflicts.append(source)
    return out, conflicts


def _form_report(db, app, row, business, step, work, parent):
    form = business.get('sheet')
    if not form or form['code']=='smoke':
        return {}, ''
    fields = form['fields'][business['steps'].index(step)]
    existing = work.supplied.get('answers')
    sheet = db.scalar(_query(row))
    carried = {}
    if parent and parent['answers'] and existing is None:
        if not sheet or sheet.parent_id != parent['id']:
            raise InputNeeded(['来源核验意见'], '请核对关联任务与来源档案。')
        # inherited() restricts each parent/child pair to its signed transferable facts.
        carried = {f['label']:parent['answers'][f['key']] for f in fields if parent['answers'].get(f['key'])}
    answers = existing if existing is not None else _facts(
        row.description, fields, [f for group in form['fields'] for f in group], carried)
    missing = [f['label'] for f in fields if f.get('required') and not answers.get(f['key'])]
    if (form['code'] == 'pest' and submitted(row).get('approval') == '同意防治'
            and existing is None):
        missing.extend(f['label'] for f in fields if f['key'] in ('work', 'recheck')
                       and not answers.get(f['key']))
    if missing:
        if parent and parent.get('source_plan') and not (answers.get('plan_ref') and answers.get('scope')):
            raise InputNeeded(missing, '请对照造林批复，核对批准计划编号和作业范围。')
        raise InputNeeded(missing)
    try:
        if not sheet:
            raise HTTPException(409, '业务表单不可用。')
        clean, suggestion = recommendation(db, app, row, answers, sheet=sheet)
    except HTTPException as exc:
        if exc.status_code == 422 or (exc.status_code == 409 and '设备' in exc.detail):
            raise InputNeeded([f['label'] for f in fields], str(exc.detail)) from None
        raise
    if carried:
        suggestion = '沿用灾损复核记录。' + suggestion
    return {'answers':clean, 'suggestion':suggestion}, suggestion


def execute(db, p, app, row, work):
    from .industry_incident_evidence import evidence_basis, reasoning_records
    from .industry_incidents import is_smoke, reports_for
    from .industry_observation import incident_readings, latest_readings, read_observations
    steps, step, _ = _current(app, row)
    if (not is_agent(app, step) or step['id']!=work.step_id or work.agent!=step['agent']
            or row.status!='pending' or row.accepted_by or work.state!='queued'):
        raise HTTPException(409, '任务已变化。')
    started = now()
    supplied = {k:v for k,v in work.supplied.items() if k not in ('previous', 'origin_token')}
    from .industry_objects import inherited, verify_origin
    business = _business(app, row.business_key)
    code = (business.get('sheet') or {}).get('code')
    first = not row.history and step == steps[0] and code in ('tending', 'planting')
    try:
        # A revised opinion may change the meaning of the original assignment.
        # Require a fresh operator acknowledgement before reusing that first step.
        verify_origin(db, p, app, row, work.supplied.get('origin_token'), worker=not first)
    except HTTPException as exc:
        raise InputNeeded(['来源核验意见'], str(exc.detail)) from None
    choice = supplied.get('condition_met')
    edges = _edges(steps)
    if (step['id'],choice) not in edges:
        raise InputNeeded([step['condition']], '请确认流程分支')
    destination = edges[step['id'],choice]
    if destination and any(item['step_id']==destination for item in row.history):
        raise HTTPException(409,'流程存在重复步骤。')
    origin = inherited(db, p, app, row)
    report, suggestion = _form_report(db, app, row, business, step, work, origin if first else None)
    smoke = is_smoke(app, row.business_key)
    views = incident_readings(db, p, app, row) if smoke else read_observations(db, p, app, row)
    coord = _record(db,row)
    stage = coord.stages.get(step['id']) if coord else None
    if stage == 'observe':
        # The observation step reports current conditions per feed. Keep
        # earlier measurements for the contradiction check and original trail.
        findings, conflicts = _observed(latest_readings(views), supplied.get('findings', {}))
        continue_field = bool(row.history and row.history[-1].get('continue_field'))
        if not findings and not continue_field:
            raise InputNeeded(['摄像头、传感器或遥感影像'], '暂无匹配的观测，请补充核查结果', watch=True)
        report['findings'] = findings
        suggestion = describe(findings)+'。' if findings else '观测资料不足，已交现场人员继续核查。'
        if conflicts:
            suggestion += '同一来源的结论不一致，请现场核实。'
    elif stage in ('collect','assess'):
        suggestion = _summary(row, coord, None)['suggestion']
    elif step['agent']=='多模感知智能体' and not (views or report or supplied.get('note')):
        raise InputNeeded(['观测结果'], '暂无匹配的观测，请补充核查结果')
    records = list(row.history)
    if smoke:
        records = reasoning_records(db, row)
        records.extend(reports_for(db, row))
        if stage == 'assess':
            # Recompute the recommendation from current admissible evidence.
            suggestion = ''
    if supplied:
        records.append(supplied)
    if not suggestion and not records and not views and not row.description:
        raise InputNeeded([step['output']], '请补充办理依据')
    if not records and row.description:
        records = [dict(note=row.description)]
    prior = []
    if origin:
        prior = [{k: origin[k] for k in ('id', 'date', 'note')}]
    elif step['agent'] == '业务智能体' and (smoke or not business.get('sheet')):
        prior = _prior(db, row)
    context = dict(records=records, answers={**submitted(row), **report.get('answers', {})},
                   experience=prior, observations=views, suggestion=suggestion,
                   entity_ids=list(dict.fromkeys(v['entity_id'] for v in views if v.get('entity_id'))))
    if step['agent']=='多模感知智能体':
        summary = '；'.join(dict.fromkeys(v['summary'] for v in views[:8] if v.get('summary')))
        text = '\n'.join(dict.fromkeys(i for i in [suggestion, summary, supplied.get('note')] if i))
        result = dict(note=text, method='observations' if views else 'submitted_evidence')
    else:
        result = reason(db,p,app,row,step,context)
    if result.get('model_status') in ('unavailable','uncertain'):
        raise ModelPending(result['model_status'])
    if result.get('missing'):
        raise InputNeeded(result['missing'])
    if not result.get('note','').strip():
        raise InputNeeded([step['output']])
    basis = evidence_basis(db, p, app, row, views) if smoke and stage == 'assess' else None
    if basis and (basis['links'].get('aircraft') or any(v.get('context') for v in views)):
        from .fire_fusion import combine
        fusion = combine(views,records,basis['links'].get('aircraft'),has_location='location' in basis['links'],
                         renewed=basis['renewed'])
        if fusion:
            text = '。'.join([fusion['title'], *fusion['reasons']])
            if fusion['conflict'] or any(v.get('context_alert') for v in views):
                result['assessment'] = {'status': '待复核', 'reason': text}
                result['note'] = text
            else:
                result['note'] = text+'。'+result['note']
    if basis and basis['renewed']:
        warning = '同一地点再次报警，已另行接警，请一并核对。'
        result['assessment'] = {'status': '待复核', 'reason': warning}
        result['note'] = '待复核。' + warning
    completed = now()
    if stage == 'assess' and result.get('assessment'):
        report['assessment'] = {**result['assessment'], 'at': _stamp(completed),
                                'observed_at': max((v['observed_at'] for v in views),default=None)}
    receipt = {k:result[k] for k in ('method','model_status','call_id','evidence_counts') if k in result}
    receipt.update(observations=[v['observation_id'] for v in views], basis=digest(context),
                   version=row.version, revision=app['automation_revision'])
    if basis:
        receipt['incident'] = basis
    if origin:
        receipt['source_review'] = origin['token']
    if prior:
        receipt['experience_id'] = prior[0]['id']
    item = dict(step_id=step['id'], role=step['agent'], agent=step['agent'], method=result['method'],
                note=result['note'], condition_met=choice, attachment_ids=supplied.get('attachment_ids',[]),
                accepted_at=_stamp(started), completed_at=_stamp(completed), **report)
    from .industry_improvement import reminder
    trial = reminder(db, p, app, row, step['agent'])
    if trial:
        item['improvement'], receipt['improvement'] = trial
    if supplied.get('note') and supplied['note'] not in item['note']:
        item['note'] += '\n补充资料：'+supplied['note']
    row.history = [*row.history, item]
    row.current_step_id, row.version = destination, row.version+1
    if not destination:
        row.status, row.completed_at = 'completed', completed
        from .industry_objects import archive
        archive(db, app, row)
    work.state,work.finished_at,work.receipt,work.waiting = 'complete',completed,receipt,{}
    audit(db,p,'industry.agent.completed',row.id,dict(step_id=work.step_id, agent=work.agent, **receipt))
    enqueue(db,app,row)

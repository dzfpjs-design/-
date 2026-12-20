"""Optional local coordination for user-confirmed trial workflows.

The rules below only read explicitly classified exercise reports. No imported
media, simulated flight status, free text or draft ever counts as a finding.
"""
from fastapi import HTTPException
from sqlalchemy import ForeignKey, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .models import Base, Row, Scoped
from .setup_trial import _edges


class IndustryCoordination(Row, Scoped, Base):
    __tablename__ = 'industry_coordination'
    task_id: Mapped[str] = mapped_column(ForeignKey('industry_tasks.id'), unique=True)
    stages: Mapped[dict] = mapped_column(JSONB)
    draft: Mapped[dict] = mapped_column(JSONB, default=dict)


def profile(steps):
    """Match responsibilities in execution order, independent of names or industry."""
    if any(s.get('condition') for s in steps):
        return None
    edges, by_id = _edges(steps), {s['id']: s for s in steps}
    ordered, key = [], steps[0]['id']
    while key and key not in ordered:
        ordered.append(key)
        key = edges[key, None]
    if key or len(ordered) != len(steps):
        return None
    agents = [by_id[k]['agent'] for k in ordered]
    # Require a human coordinator, a field handoff and final human review.
    required = ['人工确认', '多模感知智能体', '人工确认', '数据管理智能体', '业务智能体', '人工确认']
    for start in range(len(agents) - len(required) + 1):
        if agents[start:start+len(required)] == required and start+len(required) == len(agents):
            stages = ['intake'] * start + ['dispatch', 'observe', 'field', 'collect', 'assess', 'decide']
            return dict(zip(ordered, stages))
    return None


def _create_coordination(db, app, row):
    biz = next(b for b in app['businesses'] if b['key'] == row.business_key)
    stages = profile(biz['steps'])
    if not stages:
        raise HTTPException(422, '此流程未设置完整的协同核查岗位。')
    db.add(IndustryCoordination(workspace_id=row.workspace_id, task_id=row.id, stages=stages))


def _record(db, row):
    return db.scalar(select(IndustryCoordination).where(
        IndustryCoordination.workspace_id == row.workspace_id, IndustryCoordination.task_id == row.id))


def require_flight(db, app, row):
    from .fire_joint_dispatch import guard
    guard(db, row)
    record = _record(db, row)
    if not record or record.stages.get(row.current_step_id) != 'dispatch':
        raise HTTPException(409, '请在调度步骤办理无人机任务。')


_LABELS = {'camera': '摄像头', 'sensor': '环境传感器', 'satellite': '遥感影像', 'field': '现场'}
_VALUES = {'alarm': '发现异常', 'clear': '未见异常', 'unknown': '无法核实'}
_ALLOWED = {'observe': {'camera', 'sensor', 'satellite'}, 'field': {'field'}}


def describe(values):
    return '，'.join(name + _VALUES[values[key]] for key, name in _LABELS.items() if key in values)


def _advice(values):
    field = values.get('field')
    views = {v for k, v in values.items() if k != 'field' and v != 'unknown'}
    if 'alarm' in views and 'clear' in views or field in ('alarm', 'clear') and views - {field}:
        return '待复核', '各路反馈不一致。请核对时间、位置和覆盖范围，安排再次核查。'
    if field not in ('alarm', 'clear'):
        return '待复核', '缺少明确的现场结论。请联系现场人员补充反馈。'
    if values.get('camera') == 'unknown' and views:
        if field == 'alarm':
            return '待复核', '现场与其他观测已报告异常，请立即跟进处置，并补充摄像头画面。'
        return '待复核', '摄像头未能核实，请补充同一地点、时段的画面。'
    if not views:
        return '待复核', '仅有现场结论，缺少可交叉核对的观测。请补充同一地点、时段的观测。'
    if field == 'alarm':
        return '异常', '现场与观测均报告异常。请负责人确认处置安排并跟踪结果。'
    return '未见异常', '现场与可用观测均未见异常。请负责人核对覆盖范围，决定是否继续观察。'


def _summary(row, record, flight):
    values = {}
    files = 0
    for item in row.history:
        values.update(item.get('findings', {}))
        files += len(item.get('attachment_ids', []))
    status, reason = _advice(values)
    stage = record.stages.get(row.current_step_id, 'archived')
    if stage in ('decide','archived'):
        assessment = next((s['assessment'] for s in reversed(row.history)
                           if s.get('agent')=='业务智能体' and s.get('assessment')), None)
        if assessment:
            status, reason = assessment['status'], assessment['reason']
    information = describe(values) or '尚未提交观测'
    inventory = f'{information}。已提交 {files} 张附件。'
    if flight:
        # Legacy flight records contain no verified imagery.
        inventory += '无有效无人机影像，未计入观测。'
    advice = f'建议 · {status}。{reason}'
    suggestion = {'collect': inventory, 'assess': advice + ' ' + information + '。'}.get(stage)
    return dict(stage=stage, inventory=inventory, advice=advice if stage in ('assess', 'decide', 'archived') else None,
                suggestion=suggestion, flight=flight)


def coordinated_view(db, p, app, row, result):
    record = _record(db, row)
    if record:
        from .industry_flight import flight_summary
        flight = flight_summary(db, p, app, row)
        result['coordination'] = _summary(row, record, flight)
        if row.accepted_by == p.user_id and row.status == 'in_progress' and result['can_handle']:
            result['findings'] = record.draft
    return result


def classify(db, p, app, row, body):
    record = _record(db, row)
    findings = body.findings
    if not record:
        if findings:
            raise HTTPException(422, '此任务未启用协同核查。')
        return {}
    stage = record.stages[row.current_step_id]
    allowed = _ALLOWED.get(stage, set())
    if 'findings' not in body.model_fields_set:
        findings = record.draft
    if not set(findings).issubset(allowed):
        raise HTTPException(422, '请只提交本步骤的核查结果。')
    if body.action == 'save':
        record.draft = dict(findings)
        return {}
    if allowed and not findings:
        raise HTTPException(422, '请选择核查结果，信息不足时请选择无法核实。')
    report = {}
    if stage == 'dispatch':
        from .industry_flight import dispatch_receipt, flight_summary
        report = dispatch_receipt(db, p, app, row, continue_field=body.continue_field)
        flight = flight_summary(db, p, app, row)
        if flight and flight['status'] != 'ended':
            raise HTTPException(409, '飞行任务尚未结束，请先核对任务状态。')
    if stage == 'decide':
        from .industry_flight import require_receipt
        require_receipt(db, p, app, row)
    record.draft = {}
    return {'findings': dict(findings)} if findings else report

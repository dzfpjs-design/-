"""Production and equipment workflows. The advice never dispatches work."""
from datetime import datetime
from decimal import Decimal

from .forest_schema import field, scene, step


def _choice(key, label, *choices):
    return field(key, label, 'select', choices=choices)


def _schedule(*, issue=False):
    return (
        field('operator_name', '经办人' if issue else '作业负责人或班组'),
        _choice('movement', '出库方式', '领用', '调拨', '未出库') if issue else
        field('equipment_id', '机具编号', required=False, hint='人工操作可留空，使用机具请填写统一编号'),
        field('start_at', '计划开始时间', 'datetime', required=False, hint='使用机具时须填写起止时间'),
        field('end_at', '计划结束时间', 'datetime', required=False),
    )


def _area_plan():
    return (field('plan_ref', '批准计划编号'), field('scope', '批准作业范围'),
            field('planned_area', '批准面积（亩）', 'number', minimum=0))


def _hours():
    return field('machine_hours', '实际台时（小时）', 'number', minimum=0, required=False,
                 hint='使用机具时填写，未运行填 0')


def _actual():
    return (
        field('actual_area', '实际作业面积（亩）', 'number', minimum=0),
        field('work_log', '现场作业记录', hint='记录实际范围、时间、人员、材料和异常'),
        _hours(),
        _choice('variance', '与批准方案对照', '一致', '范围不符', '时间不符', '措施不符', '机具故障'),
    )


def _quality():
    return (_choice('verdict', '质量核验', '合格', '需整改', '待核查'),
            field('basis', '核验依据及处置意见'))


def _cost():
    return field('cost', '实际投入（元）', 'number', minimum=0, required=False)


PACK = {
    'planting': scene(
        '造林种草作业', '造林或种草计划已获批准', '小班作业履历、质量结论及后续管护安排',
        step('核对造林计划', '数据管理智能体', '核对小班档案、批准界线和质量要求。', '作业依据',
             *_area_plan(), field('standard', '种苗或草种及验收要求')),
        step('调查立地与道路', '多模感知智能体', '核对现场条件，明确整地、栽植顺序和物料。', '作业方案',
             field('site', '立地、道路及整地情况'), field('method', '作业顺序和材料安排'),
             _choice('readiness', '现场条件', '符合要求', '需补充调查', '暂不具备')),
        step('审核作业安排', '生产负责人', '确认人员、材料、机具和作业时段。', '批准的作业安排', *_schedule()),
        step('登记施工实绩', '现场负责人', '对照批准计划登记实际投入和完成范围。', '施工记录', *_actual()),
        step('验收与管护安排', '质量核验员', '核验质量，按需安排成活调查或补植。', '验收结论与跟踪事项',
             *_quality(), _choice('followup', '后续安排', '成活调查', '保存情况调查', '补植或管护', '复核', '无需跟踪'),
             field('survey_on', '计划调查日期', 'date', required=False))),
    'harvest': scene(
        '抚育采伐作业', '年度经营计划下达并确定作业小班', '经营履历、机具投入、成本与复核事项',
        step('核对批准范围', '数据管理智能体', '核对年度计划、林分资料和批准措施。', '经营依据',
             *_area_plan(), field('method', '批准措施及质量要求')),
        step('检查工序与资源', '业务智能体', '按林分、道路及机具适用条件核对工序依赖。', '作业顺序',
             field('site', '林分、地形道路及机具适用情况'), field('sequence', '工序顺序及人员要求'),
             _choice('dependency', '前置作业', '无前置作业', '已完成', '未完成')),
        step('确认人员和机具', '生产负责人', '核对人员安排和占用时段，确认后告知资源监测人员。', '作业安排',
             *_schedule()),
        step('核对现场变化', '多模感知智能体', '核实变化范围、实施时间和实际措施。', '现场实绩与偏差', *_actual()),
        step('核验质量与投入', '质量核验员', '核对质量、台时和成本，标记需调查的变化。', '质量与成本记录',
             *_quality(), _cost(), field('monitoring', '后续林分调查安排', required=False))),
    'fruit': scene(
        '林果采收作业', '有采收计划并进入成熟期调查', '采收实绩、设备台时、投入及剩余任务安排',
        step('明确采收目标', '业务智能体', '核对采收批次、目标产量和成熟情况。', '采收批次',
             field('plan_ref', '计划或批次编号'), field('crop', '采收品种'),
             field('planned_kg', '计划采收量（千克）', 'number', minimum=0),
             _choice('maturity', '成熟情况', '适宜采收', '部分成熟', '尚未成熟')),
        step('核对采收条件', '多模感知智能体', '核对天气、现场、人员和设备检查记录。', '作业前检查',
             _choice('equipment_check', '机具检查', '人工采收', '检查合格', '检查不合格'),
             _choice('readiness', '人员和现场条件', '符合要求', '需补充调查', '暂不具备'),
             field('conditions', '现场要求和检查依据')),
        step('审核采收安排', '生产负责人', '按成熟情况确认人员、设备和时段。', '采收安排', *_schedule()),
        step('反馈进度与异常', '采收负责人', '登记实收量、机具使用情况及中断原因。', '采收记录',
             field('actual_kg', '实际采收量（千克）', 'number', minimum=0), _hours(),
             _choice('incident', '作业情况', '正常', '设备故障', '天气变化', '现场条件变化'),
             field('incident_note', '异常及已采取的措施', required=False)),
        step('核算并确定后续安排', '生产负责人', '核算投入，确认剩余批次和异常处置。', '批次结论',
             _choice('decision', '处理决定', '采收结束', '更换设备', '跨库调拨', '改期采收', '补充核查'),
             _cost(), field('decision_note', '调整安排或结束依据', required=False))),
    'equipment': scene(
        '机械库与装备管理', '业务任务提出机具需求', '机具领用、归还、维保及可用性记录',
        step('匹配机具档案', '数据管理智能体', '按任务要求核对机具档案和存放地点。', '机具需求',
             field('equipment_id', '机具编号', hint='扫码或手工录入统一编号'), field('task_ref', '关联作业单号'),
             field('store', '存放地点'), field('capability', '作业需求和机具适用条件')),
        step('检查可用情况', '多模感知智能体', '核对检查记录，联网设备可补充位置和故障信息。', '出库前检查',
             _choice('source', '检查方式', '人工检查', '扫码核对', '联网状态与现场检查'),
             _choice('availability', '检查结果', '可用', '已占用', '不适用', '故障', '待保养'),
             field('inspection', '检查记录')),
        step('确认领用或调拨', '库管员', '确认经办人及机具使用时段，不可用时登记未出库。', '出库记录',
             *_schedule(issue=True)),
        step('登记使用与归还', '现场经办人', '核实台时、耗材、故障和归还检查情况。', '归还检查',
             _choice('return_check', '归还情况', '正常归还', '故障停用', '需保养', '未出库'),
             field('returned_at', '实际归还时间', 'datetime', required=False), _hours(),
             field('usage', '使用、耗材和异常记录', required=False)),
        step('确认维保和可用状态', '装备管理员', '核对维保和复验记录，确认受影响任务的安排。', '可用性结论',
             _choice('result', '机具处置', '正常入库', '保留原状态', '停用待修', '停用保养', '维保后待复验', '维保复验合格', '维保复验未通过'),
             field('maintenance', '维保和复验记录', required=False),
             _choice('alternative', '关联作业安排', '无需调整', '更换机具', '跨库调拨', '调整时段'))),
}


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _fmt(number):
    text = format(number, 'f')
    return text.rstrip('0').rstrip('.') if '.' in text else text


def _schedule_advice(code, v):
    start, end = v.get('start_at'), v.get('end_at')
    machine = v.get('equipment_id')
    if code == 'equipment':
        if v.get('movement') == '未出库':
            _require(not start and not end, '未出库不占用机具，请清空计划时段。')
            return '未出库，请记录原机具状态，并为关联任务核对替代机具或改期。'
        _require(v.get('availability') == '可用', '该机具不可领用或调拨，请选未出库并安排替代机具。')
    if code == 'fruit':
        if v.get('equipment_check') == '人工采收':
            _require(not machine, '选择了人工采收，请勿填入未经检查的机具。')
        else:
            _require(machine, '请填写检查合格的机具编号。')
    if start or end or machine:
        _require(start and end, '请补全计划开始和结束时间。')
        _require(datetime.fromisoformat(end) > datetime.fromisoformat(start), '计划结束时间须晚于开始时间。')
    period = f"{start.replace('T', ' ')} 至 {end.replace('T', ' ')}" if start else '时段待定'
    assignment = f"{v.get('operator_name')}，{machine or '人工作业'}，{period}。"
    if code in ('planting', 'harvest'):
        return assignment + f"请向资源监测人员提供批准范围（{v.get('scope')}）、作业时段和措施（{v.get('method')}）。"
    if code == 'equipment':
        return assignment + f"请将{v.get('movement')}记录关联至作业单 {v.get('task_ref')}。"
    return assignment + '如天气或设备条件变化，请暂停并反馈。'


def _check_hours(v):
    hours = v.get('machine_hours')
    if v.get('equipment_id'):
        _require(hours, '请登记机具实际台时，未运行填 0。')
    else:
        _require(not hours or Decimal(hours) == 0, '人工作业不能登记机具台时。')


def _unit_cost(v, amount, unit):
    if not v.get('cost') or not amount:
        return ''
    return f"按实际完成量折算 {Decimal(v['cost']) / amount:.2f} 元/{unit}。"


def _area_advice(code, index, v):
    planned = Decimal(v['planned_area'])
    _require(planned > 0, '批准面积须大于零。')
    if index == 0:
        return f"核对计划 {v.get('plan_ref')} 所列的{v.get('scope')}，批准面积 {_fmt(planned)} 亩。"
    if index == 1:
        if code == 'harvest':
            _require(v.get('dependency') != '未完成', '前置作业未完成，请确认完成后再安排人员和机具。')
            return f"按“{v.get('sequence')}”核对人员能力、工序衔接和机具空档。"
        _require(v.get('readiness') == '符合要求', '请补充现场调查，确认立地、道路和整地条件后再安排施工。')
        return '请按调查结果复核工序、苗木或草种用量和质量要求。'
    _check_hours(v)
    actual = Decimal(v['actual_area'])
    gap = planned - actual
    variance = v.get('variance')
    summary = f'完成 {_fmt(actual)} 亩，占批准面积 {actual / planned:.1%}。'
    if gap > 0:
        summary += f'尚余 {_fmt(gap)} 亩，请核对剩余安排。'
    if gap < 0:
        summary += f'超过批准面积 {_fmt(-gap)} 亩，请保留现场记录并复核边界。'
    if variance == '机具故障':
        _require(v.get('equipment_id'), '人工作业没有关联机具，请核对异常类型。')
        summary += '请登记机具故障并核对替代安排。'
    elif variance != '一致':
        summary += f'{variance}，请保留疑点并对照批准文件核查。'
    if index == 3:
        return summary
    verdict = v.get('verdict')
    if gap < 0 or variance in ('范围不符', '时间不符', '措施不符'):
        _require(verdict == '待核查', '范围、时间或措施存在偏差，请选待核查，保留疑点。')
    if verdict == '合格':
        _require(actual > 0, '未完成作业不能登记合格。')
        if gap > 0:
            summary += '质量结论仅限本次完成范围。'
    if code == 'harvest':
        return summary + _unit_cost(v, actual, '亩') + ('请核对小班履历和台时记录。' if verdict == '合格' else '请跟踪复核或整改结果。')
    followup, date = v.get('followup'), v.get('survey_on')
    if verdict != '合格':
        _require(followup in ('补植或管护', '复核'), '尚未通过验收，请安排复核或补植管护。')
    if followup in ('成活调查', '保存情况调查'):
        _require(date, '请填写后续调查日期。')
        _require(not v.get('start_at') or date >= v['start_at'][:10], '调查日期不能早于计划开始日期。')
        return summary + f'建议于 {date} 开展{followup}，记录样方和后续管护需求。'
    _require(not date, '未安排调查，请清空调查日期。')
    return summary + ('请核对小班经营记录。' if followup == '无需跟踪' else f'请关联后续{followup}任务。')


def _fruit_advice(index, v):
    planned = Decimal(v['planned_kg'])
    _require(planned > 0, '计划采收量须大于零。')
    if index == 0:
        _require(v.get('maturity') != '尚未成熟', '尚未成熟，请先复查成熟情况或调整采收批次。')
        return ('按成熟区域分批采收，保留未熟区域。' if v.get('maturity') == '部分成熟'
                else f"请按 {_fmt(planned)} 千克的采收目标核对人员和转运条件。")
    if index == 1:
        _require(v.get('equipment_check') != '检查不合格', '设备检查不合格，请更换并复查后再安排。')
        _require(v.get('readiness') == '符合要求', '请先核实人员、天气和现场条件。')
        return '请按已核实的人员和设备条件确认采收时段。'
    _check_hours(v)
    actual, incident = Decimal(v['actual_kg']), v.get('incident')
    summary = f'实收 {_fmt(actual)} 千克，完成 {actual / planned:.1%}。'
    if planned > actual:
        summary += f'距目标还差 {_fmt(planned - actual)} 千克。'
    if incident != '正常':
        _require(v.get('incident_note'), '请记录异常及已采取的措施。')
    if incident == '设备故障':
        _require(v.get('equipment_id'), '人工采收没有关联设备，请核对异常类型。')
        summary += '请反馈设备故障，核对备用机具、跨库调拨或改期方案。'
    elif incident != '正常':
        summary += '请重新核对天气和现场条件，确认下一次采收时段。'
    if index == 3:
        return summary
    decision = v.get('decision')
    if decision == '采收结束' and (actual < planned or incident != '正常'):
        _require(v.get('decision_note'), '未达目标或作业中断，请说明结束依据或安排后续采收。')
    if decision in ('更换设备', '跨库调拨'):
        _require(v.get('equipment_id'), '原计划为人工采收，改用机具前请重新检查设备条件。')
    return summary + _unit_cost(v, actual, '千克') + (
        '请汇总该批次投入及采收记录。' if decision == '采收结束' else f'建议另行安排{decision}，确认条件后再实施。')


def _equipment_advice(index, v):
    if index == 0:
        return f"请到{v.get('store')}核对机具 {v.get('equipment_id')} 的位置、能力及维保记录。"
    availability = v.get('availability')
    if index == 1:
        if availability == '可用':
            return '请核对关联作业的机具占用时段，再办理领用或调拨。'
        return f'检查结果为{availability}，请登记未出库并考虑更换机具、调拨或调整时段。'
    issued = v.get('movement') != '未出库'
    returned = v.get('return_check')
    if index == 3:
        if not issued:
            _require(returned == '未出库' and not v.get('returned_at') and
                     Decimal(v.get('machine_hours', '0')) == 0, '未出库不能登记归还时间或使用台时。')
            return '机具未出库，请保留检查结论并确认关联作业安排。'
        _require(returned != '未出库' and v.get('returned_at'), '机具已出库，请登记实际归还时间和检查结果。')
        _check_hours(v)
        _require(v.get('usage'), '请登记实际使用、耗材和异常情况。')
        if returned != '正常归还':
            return '请暂停再次领用，登记维保需要并核对受影响的作业。'
        returned_at = datetime.fromisoformat(v['returned_at'])
        if returned_at > datetime.fromisoformat(v['end_at']):
            return '实际归还晚于计划结束时间，请核对后续领用是否受影响。'
        if returned_at < datetime.fromisoformat(v['start_at']):
            return '实际归还早于计划开始时间，请核对调度变更和领用记录。'
        return '归还检查正常，请核对耗材、台时和下一次保养安排。'
    result = v.get('result')
    fault = returned in ('故障停用', '需保养') or availability in ('故障', '待保养')
    if not issued and not fault:
        _require(result == '保留原状态', '未出库且无需维保，请保留原状态。')
        return '未出库，不变更机具可用状态。请确认关联任务后续安排。'
    _require(result != '保留原状态', '请根据归还或故障检查结果确认处置。')
    if result == '正常入库':
        _require(not fault, '检查发现故障或保养需求，请先登记维保，复验合格后再恢复可用。')
        return '检查正常，请更新机具使用履历和存放位置。'
    _require(v.get('maintenance'), '请填写维保情况及相应的复验记录。')
    if result == '维保复验合格':
        return '已登记复验合格，可按流程恢复可用。请核对关联作业的最新安排。'
    return f"机具仍应停用。关联作业安排为{v.get('alternative')}，请核对受影响的任务。"


def advise(code, index, values):
    if code not in PACK or not 0 <= index < len(PACK[code]['steps']):
        raise ValueError('请核对生产业务和当前步骤。')
    if index == 2:
        return _schedule_advice(code, values)
    if code == 'equipment':
        return _equipment_advice(index, values)
    if code == 'fruit':
        return _fruit_advice(index, values)
    return _area_advice(code, index, values)

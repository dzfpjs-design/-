"""Fabricated operations and inventory records. No database or device access."""
import pytest

from generic_agents.forest_operations import PACK, advise


VALID = {
    'planting': {
        'plan_ref': '示例造林甲', 'scope': '试验地甲北侧', 'planned_area': '12.5', 'standard': '按样方核对株距和苗木品种',
        'site': '坡缓，便道通畅，已整地', 'method': '先整地后栽植，苗木分批领取', 'readiness': '符合要求',
        'operator_name': '示例甲班', 'equipment_id': 'TEST-P01', 'start_at': '2026-12-22T08:00',
        'end_at': '2026-12-22T12:00', 'actual_area': '12.5', 'work_log': '甲班上午按批准范围完成栽植',
        'machine_hours': '3.5', 'variance': '一致', 'verdict': '合格', 'basis': '抽查样方符合计划',
        'followup': '成活调查', 'survey_on': '2027-03-12',
    },
    'harvest': {
        'plan_ref': '示例抚育乙', 'scope': '试验地乙西侧', 'planned_area': '8', 'method': '割灌，保留目标树',
        'site': '林下灌木密集，便道可通行', 'sequence': '乙班分片割灌后清理', 'dependency': '已完成',
        'operator_name': '示例乙班', 'equipment_id': 'TEST-H01', 'start_at': '2026-12-22T08:00',
        'end_at': '2026-12-22T16:00', 'actual_area': '8', 'work_log': '乙班当日按计划完成，耗用一份耗材',
        'machine_hours': '5', 'variance': '一致', 'verdict': '合格', 'basis': '复核样区和边界均符合',
        'cost': '604.80', 'monitoring': '下一季度检查目标树生长',
    },
    'fruit': {
        'plan_ref': '示例采收丙', 'crop': '柑橘', 'planned_kg': '100', 'maturity': '适宜采收',
        'equipment_check': '检查合格', 'readiness': '符合要求', 'conditions': '已核对人员和现场检查单',
        'operator_name': '示例丙班', 'equipment_id': 'TEST-F01', 'start_at': '2026-12-22T08:00',
        'end_at': '2026-12-22T11:00', 'actual_kg': '100', 'machine_hours': '2', 'incident': '正常',
        'decision': '采收结束', 'cost': '230',
    },
    'equipment': {
        'equipment_id': 'TEST-E01', 'task_ref': '示例作业丁', 'store': '示例甲库', 'capability': '辅助转运',
        'source': '人工检查', 'availability': '可用', 'inspection': '已核对编号和检查单',
        'operator_name': '示例丁班', 'movement': '领用', 'start_at': '2026-12-22T08:00',
        'end_at': '2026-12-22T11:00', 'return_check': '正常归还', 'returned_at': '2026-12-22T10:40',
        'machine_hours': '2', 'usage': '转运完成，无异常', 'result': '正常入库', 'alternative': '无需调整',
    },
}


def _record(code, **changes):
    return {key: value for key, value in {**VALID[code], **changes}.items() if value is not None}


@pytest.mark.parametrize('code', VALID)
def test_approved_workflow_with_only_fields_known_at_each_step(code):
    values = {}
    for index, node in enumerate(PACK[code]['steps']):
        assert 1 <= len(node['fields']) <= 4
        for f in node['fields']:
            key = f['key']
            value = VALID[code].get(key)
            assert value or not f['required']
            if value:
                assert not f['choices'] or value in f['choices']
                values[key] = value
        assert advise(code, index, values).strip()
    assert values == VALID[code]
    assert PACK[code]['steps'][-1]['agent'] == '人工确认'


@pytest.mark.parametrize('code', VALID)
def test_machine_needs_ordered_time_window(code):
    for end in [None, '2026-12-22T08:00', '2026-12-21T12:00']:
        with pytest.raises(ValueError, match='时间'):
            advise(code, 2, _record(code, end_at=end))


def test_manual_work_does_not_need_a_machine_and_acceptance_needs_a_survey_date():
    manual = _record('planting', equipment_id=None, machine_hours=None, start_at=None, end_at=None)
    assert '人工作业' in advise('planting', 2, manual)
    assert '成活调查' in advise('planting', 4, manual)
    with pytest.raises(ValueError, match='人工作业'):
        advise('planting', 3, {**manual, 'machine_hours': '1'})
    with pytest.raises(ValueError, match='调查日期'):
        advise('planting', 4, _record('planting', survey_on=None))
    with pytest.raises(ValueError, match='早于'):
        advise('planting', 4, _record('planting', survey_on='2026-12-20'))
    with pytest.raises(ValueError, match='现场调查'):
        advise('planting', 1, _record('planting', readiness='需补充调查'))


def test_harvest_stops_before_incomplete_dependencies_and_retains_observed_overrun():
    with pytest.raises(ValueError, match='前置'):
        advise('harvest', 1, _record('harvest', dependency='未完成'))
    assert '资源监测' in advise('harvest', 2, VALID['harvest'])
    assert '75.60 元/亩' in advise('harvest', 4, VALID['harvest'])
    over = _record('harvest', actual_area='8.00000001')
    assert '超过批准面积 0.00000001 亩' in advise('harvest', 3, over)
    for changed in [over, _record('harvest', variance='措施不符'), _record('harvest', variance='时间不符')]:
        with pytest.raises(ValueError, match='待核查'):
            advise('harvest', 4, changed)
        assert '复核' in advise('harvest', 4, {**changed, 'verdict': '待核查'})
    with pytest.raises(ValueError, match='大于零'):
        advise('harvest', 0, _record('harvest', planned_area='0'))


def test_fruit_conditions_failure_recovery_and_no_spurious_unit_cost():
    with pytest.raises(ValueError, match='复查'):
        advise('fruit', 0, _record('fruit', maturity='尚未成熟'))
    with pytest.raises(ValueError, match='检查不合格'):
        advise('fruit', 1, _record('fruit', equipment_check='检查不合格'))
    with pytest.raises(ValueError, match='机具编号'):
        advise('fruit', 2, _record('fruit', equipment_id=None))
    failed = _record('fruit', actual_kg='0', incident='设备故障', incident_note='已暂停该批次')
    assert '备用机具' in advise('fruit', 3, failed)
    with pytest.raises(ValueError, match='结束依据'):
        advise('fruit', 4, failed)
    adjustment = advise('fruit', 4, {**failed, 'decision': '跨库调拨'})
    assert '跨库调拨' in adjustment and '元/千克' not in adjustment
    assert '2.30 元/千克' in advise('fruit', 4, VALID['fruit'])
    delayed = _record('fruit', incident='天气变化', incident_note='暂缓', actual_kg='61.7')
    assert '38.3 千克' in advise('fruit', 3, delayed)


def test_equipment_unavailable_no_booking_then_repair_and_reinspection():
    blocked = _record('equipment', availability='故障')
    with pytest.raises(ValueError, match='未出库'):
        advise('equipment', 2, blocked)
    held = _record('equipment', availability='故障', movement='未出库', start_at=None, end_at=None,
                   return_check='未出库', returned_at=None, machine_hours=None, usage=None)
    assert '未出库' in advise('equipment', 2, held)
    assert '未出库' in advise('equipment', 3, held)
    with pytest.raises(ValueError, match='台时'):
        advise('equipment', 3, {**held, 'machine_hours': '1'})
    with pytest.raises(ValueError, match='维保'):
        advise('equipment', 4, held)
    failed = _record('equipment', return_check='故障停用', result='维保复验合格')
    assert '暂停' in advise('equipment', 3, failed)
    with pytest.raises(ValueError, match='复验记录'):
        advise('equipment', 4, failed)
    repaired = {**failed, 'maintenance': '示例维修单和复验记录'}
    assert '恢复可用' in advise('equipment', 4, repaired)
    assert '停用' in advise('equipment', 4, {**repaired, 'result': '维保复验未通过'})
    assert '后续领用' in advise('equipment', 3, _record('equipment', returned_at='2026-12-22T13:00'))

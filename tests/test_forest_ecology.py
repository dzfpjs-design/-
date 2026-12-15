"""Synthetic records for the forestry forms and pure decision rules."""
from decimal import Decimal

import pytest

from generic_agents.forest_ecology import PACK, advise


EXAMPLES = {
    'patrol': [
        dict(route='试验区甲入口至样点乙', team='巡护甲组步巡并比对航片'),
        dict(track='模拟巡护一号，轨迹与取证照片同批', change='发现疑似图斑',
             location='模拟点乙东侧，春季两次观测之间', area='0.34'),
        dict(comparison='与批复不符', basis='模拟边界图与作业图重叠范围不同，已复核阴影'),
        dict(finding='发现问题', site='现场核实临时设施超出范围，留存界址照片'),
        dict(disposal='整改复查通过', follow_up='巡护甲组复查确认设施已移除，同点照片已对照'),
    ],
    'pest': [
        dict(stand='试验松林', symptoms='样点甲冠层失绿，现场叶片取样', affected_area='1.25'),
        dict(diagnosis='确认病虫害', evidence='模拟样本检测确认食叶害虫'),
        dict(approval='同意防治', risk='样区东侧有同类虫情记录，纳入复核',
             plan='按试验方案处理样区，按样点叶片损伤复查', review_date='2026-06-10'),
        dict(work='试验组按方案完成样区处置，设备与材料详见模拟清单',
             recheck='复查同一批样株，无新增损伤'),
        dict(result='防治达标', opinion='样株记录符合试验方案，下期跟踪相邻林分'),
    ],
    'wildlife': [
        dict(source='多源联合', observed_at='2026-05-20T08:30', batch='模拟点甲首批音像', count='18'),
        dict(invalid='3', duplicates='4', dedup_rule='同一点位连续触发且影像一致'),
        dict(identification='确认物种', species='模拟样片及声音记录确认为白鹭', habitat='清晨在试验水面活动'),
        dict(decision='纳入监测成果', management='早间作业避开活动区，下一监测期复测'),
    ],
    'tending': [
        dict(stand='试验坡地混交林', goal='维持复层结构', history='模拟小班档案记载上期补植'),
        dict(survey='模拟样地五月地面调查', height='11.5', diameter='16.4', canopy='0.76'),
        dict(measure='近自然培育', design='保留天然更新层，以样地结构调查作为依据', alternative='对照保留区持续监测'),
        dict(approval='纳入经营计划', assignment='试验组负责样地，按更新层保留情况验收', monitoring='次年同季测树高和郁闭度'),
    ],
    'carbon': [
        dict(boundary='固定试验样地地上生物量', method='虚构测算方法甲版，仅供样地测试',
             parameters='模拟报告参数表甲，沿用同一组参数', unit='吨碳'),
        dict(base_date='2025-06-01', base_stock='102.28', base_source='模拟报告甲',
             base_uncertainty='基期抽样误差见模拟报告甲附表'),
        dict(current_date='2026-06-01', current_stock='105.30', current_source='模拟报告乙',
             current_uncertainty='本期抽样误差见模拟报告乙附表'),
        dict(comparable='确认可比', comparison='固定样地、碳库、单位和参数均一致'),
        dict(decision='纳入监测材料', opinion='已核对两期来源、口径与抽样误差'),
    ],
}


def check(code, index, **updates):
    values = {k: v for row in EXAMPLES[code][:index+1] for k, v in row.items()}
    values.update(updates)
    return advise(code, index, {k: v for k, v in values.items() if v is not None})


@pytest.mark.parametrize('code', EXAMPLES)
def test_synthetic_journey_matches_all_steps_and_produces_a_record(code):
    assert PACK.keys() == EXAMPLES.keys()
    steps = PACK[code]['steps']
    assert len(steps) == len(EXAMPLES[code]) and 3 <= len(steps) <= 5
    assert steps[-1]['agent'] == '人工确认' and steps[-1]['role']
    values = {}
    for i, (step, example) in enumerate(zip(steps, EXAMPLES[code], strict=True)):
        fields = step['fields']
        assert 1 <= len(fields) <= 4
        assert not values.keys() & example.keys()
        assert {f['key'] for f in fields} == example.keys()
        for f in fields:
            value = example[f['key']]
            if f['choices']:
                assert value in f['choices']
            if f['minimum'] is not None:
                assert Decimal(value) >= Decimal(f['minimum'])
            if f['maximum'] is not None:
                assert Decimal(value) <= Decimal(f['maximum'])
            if f['required']:
                assert f['label'] in advise(code, i, values)
        values.update(example)
        original = values.copy()
        result = advise(code, i, values)
        assert values == original
        assert result and not result.startswith('请补充')
        assert result == advise(code, i, values)


@pytest.mark.parametrize('code,index,changes,error', [
    ('patrol', 1, dict(change='未见变化'), '图斑位置'),
    ('patrol', 1, dict(location=None), '位置与变化时段'),
    ('patrol', 1, dict(area='0'), '面积'),
    ('patrol', 4, dict(finding='待补查'), '补充核查'),
    ('patrol', 4, dict(disposal='巡护日志归档'), '跟踪整改'),
    ('patrol', 4, dict(follow_up=None), '复查通过'),
    ('pest', 2, dict(diagnosis='待检测'), '专业确认'),
    ('pest', 2, dict(diagnosis='排除病虫害'), '专业确认'),
    ('pest', 2, dict(review_date=None), '计划复查日期'),
    ('pest', 3, dict(approval='继续监测'), '未批准'),
    ('pest', 4, dict(work=None), '实际作业'),
    ('pest', 4, dict(recheck=None), '复查记录'),
    ('pest', 4, dict(result='排除病虫害'), '专业判断'),
    ('wildlife', 0, dict(count='1.2'), '整数'),
    ('wildlife', 1, dict(invalid='15'), '超过'),
    ('wildlife', 1, dict(duplicates='0.5'), '整数'),
    ('wildlife', 1, dict(dedup_rule=None), '判定依据'),
    ('wildlife', 2, dict(invalid='14'), '0 条'),
    ('wildlife', 2, dict(species=None), '鉴别证据'),
    ('wildlife', 3, dict(identification='待鉴定'), '保留原始记录'),
    ('tending', 1, dict(diameter='0'), '胸径'),
    ('tending', 1, dict(diameter=None, height=None, canopy=None), '至少'),
    ('tending', 3, dict(assignment=None), '分工'),
    ('tending', 3, dict(measure='继续监测'), '调整方案'),
    ('carbon', 2, dict(current_date='2025-06-01'), '晚于基期'),
    ('carbon', 2, dict(current_date='2025-05-31'), '晚于基期'),
    ('carbon', 4, dict(comparable='不可比'), '复算'),
    ('carbon', 4, dict(base_uncertainty=None), '不确定性'),
])
def test_contradictions_do_not_advance(code, index, changes, error):
    with pytest.raises(ValueError, match=error):
        check(code, index, **changes)


def test_patrol_does_not_automatically_classify_changes_or_close_rectification():
    assert '暂不定性' in check('patrol', 2)
    assert '面积待量测' in check('patrol', 1, area=None)
    assert '暂不能排除' in check('patrol', 1, change='覆盖不足', area=None, location=None)
    pending = check('patrol', 4, disposal='跟踪整改', follow_up='巡护组下周复查')
    assert '跟踪整改' in pending and '巡护组下周复查' in pending and '通过' not in pending


def test_pest_can_be_excluded_without_inventing_a_treatment_record():
    values = dict(diagnosis='排除病虫害', approval='无须防治', plan=None, risk=None, review_date=None,
                  work=None, recheck=None, result='排除病虫害', opinion='调查排除，继续观察')
    assert '不安排防治' in check('pest', 2, **values)
    assert '无防治作业' in check('pest', 3, **values)
    assert '排除病虫害' in check('pest', 4, **values)
    assert '需补充防治' in check('pest', 4, result='需补充防治', opinion='补充处置后再复查')


def test_wildlife_separates_record_counts_from_population_and_handles_empty_results():
    result = check('wildlife', 3)
    assert '有效观测 11 条' in result and '不能直接推算种群数量或活动频次' in result
    empty = dict(invalid='18', duplicates='0', dedup_rule=None, species=None, habitat=None,
                 identification='无有效记录', decision='补充调查', management='调整点位后补测')
    assert '必要时补测' in check('wildlife', 1, **empty)
    assert '暂不形成' in check('wildlife', 2, **empty)
    assert '补充调查' in check('wildlife', 3, **empty)


def test_tending_distinguishes_zero_canopy_from_missing_measurements_and_rejects_unapproved_work():
    assert '郁闭度0' in check('tending', 1, height=None, diameter=None, canopy='0')
    assert '暂不安排作业' in check('tending', 3, approval='补充调查', assignment=None)


@pytest.mark.parametrize('baseline,current,expected', [
    ('102.28', '105.30', '增加 3.02'),
    ('999999999999999.99999999', '999999999999999.99999998', '减少 0.00000001'),
    ('5.3', '5.30', '变化 0'),
])
def test_carbon_signed_change_uses_exact_reported_totals_without_conversion(baseline, current, expected):
    for i in (3, 4):
        result = check('carbon', i, base_stock=baseline, current_stock=current, unit='吨二氧化碳当量')
        assert f'{expected} 吨二氧化碳当量' in result
        assert '不能作为核证减排量' in result
        assert '2025-06-01' in result and '2026-06-01' in result


def test_carbon_does_not_show_estimate_until_comparability_has_been_verified():
    assert '3.02' not in check('carbon', 2)
    for status in ('不可比', '资料不足'):
        for index in (3, 4):
            result = check('carbon', index, comparable=status, decision='退回复算')
            assert '不计算差额' in result and '3.02' not in result
            if index == 4:
                assert '退回复算' in result

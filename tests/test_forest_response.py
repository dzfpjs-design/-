"""Synthetic workflow inputs, independent of the source report and database."""
import pytest

from generic_agents.forest_response import PACK, advise


VALID = {
    'risk': {
        'risk_window': '本周末午后', 'weather': '测试预报周五发布，降雨偏少', 'warning': '已有预警',
        'wind': '有大风提示', 'vegetation': '偏干', 'terrain': '样例山脊风口', 'history': '有记录',
        'patrol': '午后增加一轮巡查', 'watch': '示例观察点甲', 'monitor': '可用', 'risk_action': '建议加密监测',
    },
    'response': {
        'reported_at': '2026-12-22T10:10', 'fire_state': '已确认', 'exposure': '未发现人员受威胁',
        'site_report': '演练组回报现场烟点', 'road': '受阻', 'water': '已核实可用',
        'crew': '4', 'gear': '有缺口', 'feedback_at': '2026-12-22T10:20', 'progress': '情况变化需增援',
        'resources_used': '演练组已投入两人，通信装备待补', 'command': '现场负责人提出协调请求',
        'safety': '已确认安全', 'response_action': '提请协调增援', 'handover': '演练值班组跟进装备和人员',
    },
    'storm': {
        'survey_area': '42.8', 'flight': '暂不具备', 'survey_plan': '建议现场调查',
        'survey_basis': '仅现场记录', 'fallen': '15', 'washout': '0.35', 'road_loss': '受损',
        'facility_loss': '未见受损', 'equipment_loss': '受损', 'survey_ref': '演练调查单甲',
        'storm_action': '提交修复建议', 'repair_owner': '示例作业组核对修复清单',
    },
    'document': {
        'record_ref': '试办整改记录甲', 'matter': '图斑整改', 'draft_type': '整改报告',
        'due_at': '2026-12-25T10:00', 'clause': '示例规程第一条', 'comparison': '存在差异',
        'discrepancy': '缺少复核记录', 'site_check': '需现场补证', 'handling': '已完成核验',
        'progress_note': '已补交现场记录并复核', 'verification_ref': '示例核验单乙',
        'document_action': '建议销号归档', 'document_review': '已核对整改记录与复核材料',
    },
    'joint': {
        'participants': '甲组牵头，乙组复核', 'purpose': '联合核查', 'channel': '人工登记',
        'due_at': '2026-12-25T10:00', 'materials': '示例核查清单甲', 'coverage': '材料齐全',
        'approval': '已审核', 'approval_ref': '演练审核单甲', 'receipt': '已收到回执',
        'receipt_ref': '试办回执乙', 'received_at': '2026-12-24T15:00', 'feedback': '复核意见一致',
        'joint_review': '核验一致', 'joint_action': '建议办结', 'joint_note': '甲组留存试办记录',
    },
}


def _through(code, index, changes=None):
    result = {}
    for node in PACK[code]['steps'][:index + 1]:
        for f in node['fields']:
            key = f['key']
            value = (changes or {}).get(key, VALID[code].get(key))
            if value is not None:
                result[key] = value
    return advise(code, index, result)


@pytest.mark.parametrize('code', VALID)
def test_each_step_uses_only_available_fields_and_finishes_under_human_review(code):
    spec = PACK[code]
    assert 3 <= len(spec['steps']) <= 5 and spec['steps'][-1]['agent'] == '人工确认'
    values = {}
    for index, node in enumerate(spec['steps']):
        assert 1 <= len(node['fields']) <= 4
        for field in node['fields']:
            key = field['key']
            assert key not in values
            value = VALID[code].get(key)
            if value is None:
                assert not field['required']
                continue
            assert value and isinstance(value, str)
            if field['kind'] == 'select':
                assert value in field['choices']
            values[key] = value
        assert advise(code, index, values).strip()
    assert values == VALID[code]


@pytest.mark.parametrize('code,index,changes,reason', [
    ('risk', 3, {'risk_action': '维持常规监测'}, '理由'),
    ('response', 1, {'crew': '1.5'}, '整数'),
    ('response', 2, {'feedback_at': '2026-12-22T08:10'}, '早于'),
    ('response', 3, {'response_action': '排除后留档'}, '排除火情'),
    ('response', 3, {'response_action': '转灾后复查'}, '尚未反馈已控制'),
    ('response', 3, {'response_action': '转灾后复查', 'progress': '已控制待复查', 'safety': '待核实'}, '人员'),
    ('storm', 0, {'survey_plan': '建议航拍并现场调查'}, '航拍'),
    ('storm', 1, {'fallen': '2.3'}, '整数'),
    ('storm', 1, {'survey_area': '0.34999999'}, '超出'),
    ('storm', 1, {'survey_basis': '待补查'}, '调查依据'),
    ('storm', 3, {'storm_action': '未见受损'}, '损失记录'),
    ('storm', 3, {'survey_basis': '仅影像'}, '调查依据'),
    ('document', 0, {'due_at': None}, '办理期限'),
    ('document', 1, {'discrepancy': None}, '差异'),
    ('document', 2, {'verification_ref': None}, '记录编号'),
    ('document', 3, {'comparison': '依据待核'}, '尚未核实'),
    ('document', 3, {'handling': '待补证'}, '尚未核实'),
    ('joint', 1, {'approval_ref': None}, '审核记录'),
    ('joint', 1, {'purpose': '案件移送', 'approval': '仅内部协调'}, '移送'),
    ('joint', 2, {'receipt': '尚未收到'}, '请勿填写'),
    ('joint', 2, {'received_at': None}, '回执时间'),
    ('joint', 3, {'receipt': '退回补正'}, '不完整'),
    ('joint', 3, {'receipt': '尚未收到', 'joint_action': '继续跟进'}, '待核实'),
    ('joint', 3, {'coverage': '待补材料'}, '不完整'),
    ('joint', 3, {'joint_review': '存在分歧'}, '不完整'),
    ('joint', 3, {'approval': '待审核'}, '不完整'),
])
def test_conflicting_or_incomplete_records_are_actionable(code, index, changes, reason):
    with pytest.raises(ValueError, match=reason):
        _through(code, index, changes)


def test_risk_review_distinguishes_missing_information_from_low_concern():
    assert '加密' in _through('risk', 1)
    ordinary = dict(warning='暂无预警', wind='暂无提示', history='未查见记录', vegetation='未见偏干')
    assert '常规' in _through('risk', 1, ordinary)
    assert '补齐' in _through('risk', 1, {**ordinary, 'vegetation': '尚未核实'})
    assert '人工巡护' in _through('risk', 2, {'monitor': '需检修'})


def test_response_protects_urgent_handoff_and_reports_shortages():
    alert = _through('response', 0, {'fire_state': '待核实', 'exposure': '人员受威胁'})
    assert '立即' in alert and '同步' in alert and '不发送警报' in alert
    assert '可用人数待核实' in _through('response', 1, {'crew': None})
    gaps = _through('response', 1, {'crew': '0'})
    assert all(item in gaps for item in ('道路受阻', '暂无可用人员', '装备有缺口'))
    resolved = {'progress': '复核已排除', 'response_action': '排除后留档'}
    assert '排除后留档' in _through('response', 3, resolved)


def test_storm_partial_known_zero_and_multiple_repair_categories():
    repairs = _through('storm', 2, {'facility_loss': '受损'})
    assert all(word in repairs for word in ('林木清理', '补植', '道路恢复', '设施维修', '装备维护'))
    clean = dict(fallen='0', washout='0.00', road_loss='未见受损', equipment_loss='未见受损',
                 storm_action='未见受损')
    assert '未见受损' in _through('storm', 3, clean)
    unknown = dict(clean, fallen=None, washout=None, survey_basis='待补查', storm_action='补充调查')
    assert '待统计' in _through('storm', 1, unknown)
    assert '请补核' in _through('storm', 3, unknown)


def test_document_draft_keeps_origin_and_can_return_for_correction():
    draft = _through('document', 2)
    assert all(VALID['document'][k] in draft for k in ('record_ref', 'draft_type', 'clause', 'progress_note', 'verification_ref'))
    pending = dict(handling='待补证', verification_ref=None, document_action='退回补正')
    assert '退回补正' in _through('document', 3, pending)
    archive = dict(matter='日常归档', due_at=None, document_action='建议归档')
    assert '建议归档' in _through('document', 3, archive)


def test_joint_receipt_time_and_open_follow_up():
    assert '晚于' in _through('joint', 2, {'received_at': '2026-12-25T10:01'})
    assert '期限内' in _through('joint', 2, {'received_at': '2026-12-25T10:00'})
    pending = dict(receipt='尚未收到', receipt_ref=None, received_at=None,
                   joint_action='继续跟进', joint_review='待核实')
    assert '尚未收到' in _through('joint', 2, pending)
    assert '继续跟进' in _through('joint', 3, pending)

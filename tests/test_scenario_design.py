"""Pure checks on the proposed handoff, without a workspace or a database."""

import pytest

from generic_agents.material_scenarios import suggest_from_material
from generic_agents.setup_business_candidates import CandidateBundle, resolve_sources


def suggest(*paragraphs, title='险情核查'):
    texts = ['第二章 业务场景设计', '①' + title, *paragraphs]
    material = dict(id='source', version=1, hash='a' * 64, engine='native-docx-v1', status='parsed',
                    blocks=[dict(id=f'p{i}', kind='paragraph', text=t) for i, t in enumerate(texts)])
    result = suggest_from_material(material)
    flow, = CandidateBundle.model_validate(result['bundle']).candidates
    return material, flow


CLUES = '险情核查利用视频和水位测站的异常线索核查险情。'
ALERT = '达到告警条件时，立即通知值班人员并启动人工响应，同步组织补充核验；'
CHECK = '在水况和通信条件允许时，安排设备或人员复核，补充现场记录。'


def test_response_does_not_wait_for_evidence_and_ends_with_a_human_decision():
    material, flow = suggest(CLUES + ALERT + CHECK)
    receipt, plan, compare, field, collect, assess, decision = flow.steps
    assert flow.trigger == '达到告警条件时'
    assert all(len(step.name) <= 12 and step.output for step in flow.steps)
    assert receipt.agent == '人工确认' and receipt.role == '值班人员'
    assert '立即签收' in receipt.purpose and '同步' in receipt.purpose and '不得等待' in receipt.purpose
    assert plan.role == '业务负责人' and '在水况和通信条件允许时，安排设备或人员复核' in plan.purpose
    assert compare.agent == '多模感知智能体' and '视频和水位测站' in compare.purpose
    assert field.role == '现场核查人员' and '无法到场' in field.purpose and '现场反馈' in field.output
    assert collect.agent == '数据管理智能体' and '现场反馈' in collect.purpose
    assert assess.agent == '业务智能体' and '证据不足' in assess.purpose
    assert decision.agent == '人工确认' and decision.role == '业务负责人'
    assert flow.output == decision.output and all(word in flow.output for word in ('异常', '排除', '待复核', '后续意见'))
    assert all(step.next_key == 'auto' and not step.condition for step in flow.steps)
    assert all('不发送通知或调度设备' in step.inference_reason for step in flow.steps)
    assert [source.quote for step in flow.steps for source in step.sources] == [ALERT, CHECK, CLUES]
    for part in [flow, receipt, plan, compare]:
        matched, pending = resolve_sources(material, part.sources)
        assert not pending and len(matched) == len(part.sources) > 0
    for inferred in [field, collect, assess, decision]:
        assert not inferred.sources and '建议' in inferred.inference_reason


def test_response_supports_other_names_and_separate_paragraphs():
    material, flow = suggest('综合多源数据和巡查线索核查异常。',
                             '发出紧急警报时，值班人员立即签收。',
                             '派专人开展现场复核。', title='设备异常处置')
    assert flow.trigger == '发出紧急警报时'
    assert flow.steps[0].role == '值班人员' and '待复核' in flow.output
    sources = [src for step in flow.steps for src in step.sources]
    matched, pending = resolve_sources(material, sources)
    assert not pending and len(matched) == 3
    assert all('水位' not in step.purpose for step in flow.steps)


def test_notify_alone_preserves_original_conditions_and_alternatives():
    material, flow = suggest('水质复核利用水面影像及异常线索，结合采样记录核查污染信息。'
                             '达到告警条件时，立即通知值班人员，同步组织复核；'
                             '在通信和天气条件允许时，安排设备或人员复核，补充现场影像和调查情况。',
                             title='水质复核')
    assert flow.trigger == '收到水面影像及异常线索时'
    assert flow.output == '现场影像和调查情况'
    evidence, alert, check = flow.steps
    assert evidence.agent == '多模感知智能体'
    assert alert.name == '达到告警条件时，立即通知值班人员，同步组织复核'
    assert check.name == '在通信和天气条件允许时，安排设备或人员复核'
    for step in [alert, check]:
        assert step.agent == '人工确认' and step.name in step.sources[0].quote
        assert not resolve_sources(material, step.sources)[1]


@pytest.mark.parametrize('text', [
    '利用水位测站线索核实情况。' + ALERT + CHECK,
    CLUES + ALERT.replace('立即', '按时') + CHECK,
    CLUES + ALERT.replace('立即', '按时') + CHECK.replace('安排设备', '立即安排设备'),
    CLUES + ALERT.replace('启动人工响应', '不启动人工响应') + CHECK,
    CLUES + ALERT.replace('补充核验', '视频回放'),
    CLUES + ALERT + CHECK + '核查结束报主管部门审批。',
])
def test_do_not_substitute_a_generic_response_when_support_is_missing_or_a_step_would_be_lost(text):
    _, flow = suggest(text)
    assert '待复核' not in flow.output
    assert ''.join(step.purpose for step in flow.steps if step.sources) == text

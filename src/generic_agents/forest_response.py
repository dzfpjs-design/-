"""Read-only forestry recommendations for human review and follow-up."""
from decimal import Decimal

from .forest_schema import field, scene, step


def _select(key, label, *options):
    return field(key, label, 'select', choices=options)


def _damage(key, label):
    return _select(key, label, '受损', '未见受损', '待核实')


PACK = {
    'risk': scene('火险预判', '例行研判或天气、林地状况变化', '重点时段、巡护安排和设备检查建议',
        step('核对天气和预警', '数据管理智能体', '确认气象资料适用的网格与时段', '气象依据',
             field('risk_window', '重点时段', hint='填写起止日期和时段'),
             field('weather', '气象资料与发布时间', hint='可写预报来源、降水和湿度情况'),
             _select('warning', '高火险预警', '已有预警', '暂无预警', '尚未核实'),
             _select('wind', '大风提示', '有大风提示', '暂无提示', '尚未核实')),
        step('核对林地条件', '多模感知智能体', '结合植被、地形和历史记录找出重点区域', '需关注的火险线索',
             _select('vegetation', '植被水分状况', '偏干', '未见偏干', '尚未核实'),
             field('terrain', '地形与易受影响部位', hint='如山脊、风口或作业点周边'),
             _select('history', '历史火情', '有记录', '未查见记录', '尚未核实')),
        step('拟定监测安排', '业务智能体', '核对巡护频次、视频覆盖和设备情况', '监测调整建议',
             field('patrol', '建议巡护频次'),
             field('watch', '视频关注点位或覆盖缺口'),
             _select('monitor', '监测设备', '可用', '需检修', '待检查')),
        step('复核防控安排', '防火值班负责人', '确认优先事项和后续分工', '防控复核意见',
             _select('risk_action', '复核意见', '建议加密监测', '维持常规监测', '补查后再定'),
             field('risk_reason', '调整理由或补查分工', required=False))),
    'response': scene('应急处置辅助决策', '接到火情报告或现场情况变化', '现场态势、资源缺口和后续处置建议',
        step('汇总现场报告', '多模感知智能体', '标明报告时点、人员风险和火情核验状态', '现场态势摘要',
             field('reported_at', '报告时间', 'datetime'),
             _select('fire_state', '火情核验', '已确认', '待核实', '已排除'),
             _select('exposure', '人员情况', '人员受威胁', '未发现人员受威胁', '尚不清楚'),
             field('site_report', '现场反馈与来源')),
        step('核对可用资源', '数据管理智能体', '查清通行条件、水源、人员和装备缺口', '待协调资源清单',
             _select('road', '道路', '已核实可通行', '受阻', '待核实'),
             _select('water', '水源', '已核实可用', '不可用', '待核实'),
             field('crew', '已确认可用人数', 'number', minimum=0, required=False, hint='不清楚时留空'),
             _select('gear', '装备', '已核实可用', '有缺口', '待核实')),
        step('跟踪处置变化', '业务智能体', '对照现场反馈更新资源使用和调整建议', '处置进展记录',
             field('feedback_at', '反馈时间', 'datetime'),
             _select('progress', '最新进展', '处置中', '情况变化需增援', '已控制待复查', '复核已排除'),
             field('resources_used', '实际资源使用与变化', hint='如尚未投入，说明当前安排'),
             field('command', '现场负责人反馈')),
        step('复核后续安排', '应急值班负责人', '核查人员状态，记录现场指挥意见', '交接与跟踪建议',
             _select('safety', '人员状态复核', '已确认安全', '仍有人员风险', '待核实'),
             _select('response_action', '后续建议', '持续跟踪', '提请协调增援', '转灾后复查', '排除后留档'),
             field('handover', '后续责任人与交接事项'))),
    'storm': scene('台风灾后评估', '收到台风影响范围或受损线索', '损失清单、修复建议和定损材料索引',
        step('核定调查范围', '业务智能体', '按作业条件选择可行的调查方式', '灾后调查建议',
             field('survey_area', '调查范围面积（公顷）', 'number', minimum=0, required=False),
             _select('flight', '航拍条件', '已核实具备', '暂不具备', '尚未核实'),
             _select('survey_plan', '调查方式', '建议航拍并现场调查', '建议现场调查', '先查既有资料')),
        step('核对林木和林地受损', '多模感知智能体', '区分未发现损失和暂时无法统计', '林木与林地调查记录',
             _select('survey_basis', '调查依据', '影像与现场已比对', '仅现场记录', '仅影像', '待补查'),
             field('fallen', '倒伏林木（株）', 'number', minimum=0, required=False, hint='未统计请留空'),
             field('washout', '林地冲毁面积（公顷）', 'number', minimum=0, required=False, hint='未统计请留空')),
        step('整理设施损失', '数据管理智能体', '核对通行、设施、装备和调查记录', '分类修复与材料清单',
             _damage('road_loss', '道路'), _damage('facility_loss', '设施'), _damage('equipment_loss', '装备'),
             field('survey_ref', '调查或定损材料编号', required=False)),
        step('复核修复建议', '灾后评估负责人', '区分待补查项目与可转交的修复需求', '评估与交接意见',
             _select('storm_action', '复核意见', '提交修复建议', '未见受损', '补充调查'),
             field('repair_owner', '后续分工或核查结论'))),
    'document': scene('公文档案辅助处理', '收到整改、督查或归档事项', '文稿建议、条款差异和督办记录',
        step('关联原业务', '数据管理智能体', '选定已核实的原业务记录和办理时限', '公文材料目录',
             field('record_ref', '原业务记录名称或编号'),
             _select('matter', '事项类型', '图斑整改', '案件办理', '督办事项', '日常归档'),
             _select('draft_type', '拟办材料', '整改报告', '督查汇报', '归档目录'),
             field('due_at', '办理期限', 'datetime', required=False, hint='日常归档可留空')),
        step('比对依据和材料', '数据管理智能体', '核对原记录与适用条款，标出待查之处', '条款比对意见',
             field('clause', '适用依据及条款', hint='写明法规、规程或考核指标的版本与条款'),
             _select('comparison', '比对结果', '符合要求', '存在差异', '依据待核'),
             field('discrepancy', '差异或待核内容', required=False),
             _select('site_check', '现场材料', '已有现场记录', '需现场补证', '无须补证')),
        step('汇总进度并拟稿', '业务智能体', '引用处理结果和核验记录形成文稿建议', '材料草稿',
             _select('handling', '办理进度', '已完成核验', '正在办理', '待补证'),
             field('progress_note', '办理情况与结果'),
             field('verification_ref', '核验或补证记录编号', required=False)),
        step('审核归档意见', '督办审核人员', '核查材料与销号依据是否齐全', '经办建议与审核记录',
             _select('document_action', '审核意见', '建议销号归档', '建议归档', '继续督办', '退回补正'),
             field('document_review', '审核说明'))),
    'joint': scene('多主体协同', '需要多个单位协同核查、整改或移送', '协作分工、材料清单、办理回执和跟踪意见',
        step('明确协同分工', '业务智能体', '登记牵头单位、协办单位与约定时限', '协同事项清单',
             field('participants', '牵头单位、协办单位及分工'),
             _select('purpose', '协同事项', '联合核查', '整改督办', '生态修复协作', '案件移送'),
             _select('channel', '办理记录来源', '人工登记', '已授权接口的既有记录'),
             field('due_at', '约定反馈期限', 'datetime')),
        step('核对材料与授权', '数据管理智能体', '审查材料清单和共享范围，保留审批依据', '材料索引与审核状态',
             field('materials', '材料目录及编号', hint='仅填索引，不填个人敏感信息'),
             _select('coverage', '材料状态', '材料齐全', '待补材料', '共享范围待核'),
             _select('approval', '对外办理审核', '已审核', '待审核', '仅内部协调'),
             field('approval_ref', '审核记录编号', required=False)),
        step('登记回执和进度', '业务智能体', '关联实际回执并核对反馈时间', '协同进度与差异',
             _select('receipt', '反馈状态', '已收到回执', '退回补正', '尚未收到'),
             field('receipt_ref', '回执编号', required=False),
             field('received_at', '回执时间', 'datetime', required=False),
             field('feedback', '反馈要点或跟进安排')),
        step('核验协同结果', '协同事项负责人', '核查反馈与原事项是否一致并安排后续跟进', '协作核验意见',
             _select('joint_review', '结果核验', '核验一致', '存在分歧', '待核实'),
             _select('joint_action', '后续建议', '建议办结', '继续跟进', '补充材料', '提请协调'),
             field('joint_note', '核验意见与分工'))),
}


def _integer(values, key, label):
    if values.get(key):
        number = Decimal(values[key])
        if number < 0 or number != number.to_integral_value():
            raise ValueError(f'{label}请填非负整数，尚未统计请留空。')


def _risk(index, v):
    indicators = []
    if v.get('warning') == '已有预警':
        indicators.append('已有高火险预警')
    if v.get('wind') == '有大风提示':
        indicators.append('大风提示')
    if v.get('vegetation') == '偏干':
        indicators.append('植被偏干')
    if v.get('history') == '有记录':
        indicators.append('有历史火情')
    gaps = [label for key, label in (('warning', '预警'), ('wind', '风况'), ('vegetation', '植被'), ('history', '历史记录'))
            if v.get(key) == '尚未核实']
    basis = '、'.join(indicators) or ('资料不全，暂不判断风险高低' if gaps else '已核资料未见突出线索，仍需动态复核')
    if gaps:
        basis += '。待核实' + '、'.join(gaps)
    if index == 0:
        return f"关注时段为{v['risk_window']}。{basis}。请结合当地地形和植被复核。"
    if index == 1:
        action = '建议加密巡护与视频复看' if indicators else '建议补齐信息再研判' if gaps else '建议延续常规监测'
        return f"{basis}。{action}，重点关注{v['terrain']}。正式火险等级以发布信息为准。"
    if index == 2:
        backup = '设备可用，建议核对覆盖范围' if v['monitor'] == '可用' else '建议检查设备，覆盖缺口由人工巡护补充'
        return f"巡护建议为{v['patrol']}，视频关注{v['watch']}。{backup}。"
    action = v['risk_action']
    if not v.get('risk_reason') and (action == '补查后再定' or
            (action == '维持常规监测' and (indicators or gaps or v['monitor'] != '可用'))):
        raise ValueError('请填写维持常规监测的理由或补查分工。')
    return f"{v['risk_window']}拟{action}。{basis}。仅记录复核意见，未发布预警或调度设备。"


def _shortages(v):
    items = []
    if v['road'] != '已核实可通行':
        items.append('道路' + v['road'])
    if v['water'] != '已核实可用':
        items.append('水源' + v['water'])
    if not v.get('crew'):
        items.append('可用人数待核实')
    elif not Decimal(v['crew']):
        items.append('暂无可用人员')
    if v['gear'] != '已核实可用':
        items.append('装备' + v['gear'])
    return '、'.join(items)


def _response(index, v):
    if index == 0:
        if v['fire_state'] == '已排除' and v['exposure'] == '未发现人员受威胁':
            return '原报告已标记排除。请核对现场复查依据和资源使用记录。'
        alert = '人员风险需优先核实。' if v['exposure'] != '未发现人员受威胁' else ''
        return f"火情{v['fire_state']}。{alert}请立即通过既有应急渠道报告责任人，同步核实现场。本页不发送警报。"
    _integer(v, 'crew', '可用人数')
    gaps = _shortages(v)
    if index == 1:
        if gaps:
            return f'待协调事项包括{gaps}。请现场负责人核对替代资源，未确认的资源不计入可用安排。'
        return f"已登记可用人员{v['crew']}人，道路、水源和装备状态已核对。实际安排由现场负责人决定。"
    if index == 2:
        if v['feedback_at'] < v['reported_at']:
            raise ValueError('现场反馈时间不能早于报告时间。')
        follow = {'处置中': '持续跟踪人员情况与资源消耗', '情况变化需增援': '立即向现场负责人反馈增援需求',
                  '已控制待复查': '安排现场复查并核对人员状态', '复核已排除': '保留排除依据和人员状态记录'}[v['progress']]
        return f"现场反馈为{v['progress']}，建议{follow}。" + (f'请复查原缺口，包括{gaps}。' if gaps else '')
    action = v['response_action']
    if action in ('转灾后复查', '排除后留档'):
        if v['safety'] != '已确认安全':
            raise ValueError('人员状态尚未确认安全，请选择持续跟踪或提请协调增援。')
        if action == '转灾后复查' and v['progress'] != '已控制待复查':
            raise ValueError('现场尚未反馈已控制，不能转灾后复查。')
        if action == '排除后留档' and v['progress'] != '复核已排除':
            raise ValueError('缺少排除火情的复核结论，请保留跟踪。')
    priority = '请优先向现场负责人报告人员风险。' if v['safety'] != '已确认安全' else ''
    return f"{priority}建议{action}。交接安排为{v['handover']}。指挥权归现场负责人，本记录未下达指令。"


def _storm_items(v):
    actions, missing = [], []
    for key, label, action in (('fallen', '倒伏林木', '倒伏林木清理'), ('washout', '冲毁面积', '林地修复与补植')):
        if not v.get(key):
            missing.append(label)
        elif Decimal(v[key]) > 0:
            actions.append(action)
    for key, label, action in (('road_loss', '道路', '道路恢复'), ('facility_loss', '设施', '设施维修'),
                               ('equipment_loss', '装备', '装备维护')):
        if v[key] == '受损':
            actions.append(action)
        elif v[key] == '待核实':
            missing.append(label)
    if v['survey_basis'] in ('仅影像', '待补查'):
        missing.append('现场记录')
    if not v.get('survey_ref'):
        missing.append('调查材料编号')
    return actions, missing


def _storm(index, v):
    if index == 0:
        if v['survey_plan'] == '建议航拍并现场调查' and v['flight'] != '已核实具备':
            raise ValueError('航拍条件尚不具备，请先查既有资料或选择现场调查。')
        if v.get('survey_area') and Decimal(v['survey_area']) <= 0:
            raise ValueError('调查面积需大于零，范围尚不明确请留空。')
        return f"{v['survey_plan']}。请先核实作业条件并按规定办理授权，未调度无人机。"
    if index == 1:
        _integer(v, 'fallen', '倒伏株数')
        if v.get('survey_area') and v.get('washout') and Decimal(v['washout']) > Decimal(v['survey_area']):
            raise ValueError('冲毁面积超出调查范围，请核对面积和单位。')
        if v['survey_basis'] == '待补查':
            if v.get('fallen') or v.get('washout'):
                raise ValueError('尚无调查依据，请将未核实的损失数据留空。')
            return '倒伏林木和冲毁面积均待统计。请补充现场调查或已有影像，不能按无损失处理。'
        count = v['fallen'] + '株' if v.get('fallen') else '待统计'
        area = v['washout'] + '公顷' if v.get('washout') else '待统计'
        return f"{v['survey_basis']}。倒伏林木{count}，林地冲毁面积{area}。请另核道路、设施与装备。"
    actions, missing = _storm_items(v)
    summary = '建议评估' + '、'.join(actions) if actions else '已核项目未列出修复需求'
    if missing:
        summary += '。请补核' + '、'.join(missing)
    if index == 2:
        return summary + '。调查材料可供定损复核，不能直接确定赔付。'
    action = v['storm_action']
    if action == '未见受损' and (actions or missing):
        raise ValueError('尚有损失记录或缺项，请选择修复建议或补充调查。')
    if action == '提交修复建议' and (not actions or missing):
        raise ValueError('缺少完整调查依据或明确受损项目，请先补充调查。')
    return f'复核意见为{action}。{summary}。未派发修复任务。'


def _document(index, v):
    if index == 0:
        if v['matter'] != '日常归档' and not v.get('due_at'):
            raise ValueError('请填写该事项的办理期限。')
        return f"拟依据{v['record_ref']}编制{v['draft_type']}，请对照适用版本和原办理记录。"
    if index == 1:
        if v['comparison'] != '符合要求' and not v.get('discrepancy'):
            raise ValueError('请说明条款差异或待核内容。')
        site = '建议组织现场补证。' if v['site_check'] == '需现场补证' else '请核对办理进度和核验记录。'
        return f"对照{v['clause']}，登记结果为{v['comparison']}。{site}"
    if index == 2:
        if v['handling'] == '已完成核验' and not v.get('verification_ref'):
            raise ValueError('已完成核验请补充核验记录编号。')
        evidence = f"核验记录为{v['verification_ref']}。" if v.get('verification_ref') else ''
        issue = f"原比对意见为{v['discrepancy']}。" if v.get('discrepancy') else ''
        return (f"《{v['draft_type']}》草稿。{v['record_ref']}对照{v['clause']}，{v['comparison']}。"
                f"{issue}办理情况为{v['progress_note']}。当前进度为{v['handling']}。{evidence}")
    action = v['document_action']
    if action in ('建议销号归档', '建议归档'):
        if v['handling'] != '已完成核验' or v['comparison'] == '依据待核':
            raise ValueError('依据或办理结果尚未核实，请继续督办或退回补正。')
        expected = '建议归档' if v['matter'] == '日常归档' else '建议销号归档'
        if action != expected:
            raise ValueError(f"当前事项为{v['matter']}，请选择“{expected}”或退回补正。")
    return f"{v['record_ref']}的审核意见为{action}。请关联原事项保存本次记录，未正式发文、销号或归档。"


def _joint(index, v):
    if index == 0:
        action = '请登记材料交接和回执' if v['channel'] == '人工登记' else '仅核对既有授权及接口回执'
        return f"{v['purpose']}由{v['participants']}。{action}，本次不调用外部接口。"
    if index == 1:
        if v['approval'] == '已审核' and not v.get('approval_ref'):
            raise ValueError('请填写对外办理审核记录编号。')
        if v['approval'] == '仅内部协调' and (v['purpose'] == '案件移送' or v['channel'] != '人工登记'):
            raise ValueError('涉及案件移送或接口记录，请标注实际对外审核状态。')
        if v['coverage'] != '材料齐全' or v['approval'] == '待审核':
            return '材料或审核手续待补，建议保留跟进事项，不据此对外移送。'
        return '请对照材料索引和审核范围登记实际反馈，不在此发送材料。'
    if index == 2:
        if v['receipt'] == '尚未收到':
            if v.get('receipt_ref') or v.get('received_at'):
                raise ValueError('未收到回执时请勿填写回执编号或时间。')
            return '回执尚未收到，请按约定期限跟进并保留联系记录。'
        if not v.get('receipt_ref') or not v.get('received_at'):
            raise ValueError('请填写实际回执编号和回执时间。')
        timing = '晚于约定期限，请记录原因并复核后续影响' if v['received_at'] > v['due_at'] else '在约定期限内收到'
        return f"回执{v['receipt_ref']}{timing}。请核对反馈与原事项是否一致。"
    if v['receipt'] == '尚未收到' and v['joint_review'] != '待核实':
        raise ValueError('尚未收到反馈，请将结果核验标为待核实。')
    if v['joint_action'] == '建议办结' and (
            v['coverage'] != '材料齐全' or v['approval'] == '待审核'
            or v['receipt'] != '已收到回执' or v['joint_review'] != '核验一致'):
        raise ValueError('材料、审核、回执或核验结果尚不完整，请选择继续跟进、补充材料或提请协调。')
    return f"{v['purpose']}核验结果为{v['joint_review']}，本次意见为{v['joint_action']}。未对外提交材料或正式办结。"


def advise(code, index, values):
    if code not in PACK or not 0 <= index < len(PACK[code]['steps']):
        raise ValueError('请核对业务类型和当前步骤。')
    return {'risk': _risk, 'response': _response, 'storm': _storm,
            'document': _document, 'joint': _joint}[code](index, values)

"""Field review, silviculture and carbon monitoring from recorded evidence."""
from decimal import Decimal

from .forest_schema import field, scene, step


PACK = {
    'patrol': scene('森林资源智能巡护与违法图斑监管', '收到巡护计划或发现疑似变化图斑',
                    '巡护日志、图斑核查结论和整改复查安排',
        step('确认巡护安排', '巡护负责人', '核对重点区域、历史问题和道路条件，确认人员与设备覆盖。', '巡护路线与分工',
             field('route', '路线与重点复核点'),
             field('team', '巡护人员和调查方式', hint='说明可达性及监测盲区')),
        step('记录巡护发现', '多模感知智能体', '结合轨迹、打卡、现场照片和前后影像，标明变化位置与时间。', '轨迹与变化线索',
             field('track', '巡护日期、轨迹与取证记录'),
             field('change', '巡护发现', 'select', choices=('未见变化', '发现疑似图斑', '覆盖不足')),
             field('location', '图斑位置与变化时段', required=False),
             field('area', '图斑面积（公顷）', 'number', minimum=0, required=False, hint='未量测可留空')),
        step('对照档案与批复', '数据管理智能体', '对照小班边界、作业批复与历史记录，检查阴影和季节变化。', '图斑比对依据',
             field('comparison', '比对结果', 'select', choices=('未见疑点', '符合批复', '与批复不符', '疑似影像干扰', '资料不足')),
             field('basis', '档案来源与比对依据')),
        step('核实现场情况', '护林员', '现场核对边界和变化性质，记录与影像或批复不一致的原因。', '现场核查意见',
             field('finding', '核查结论', 'select', choices=('未发现问题', '发现问题', '待补查')),
             field('site', '现场情况与证据', hint='未能核实请说明原因和缺项')),
        step('确认处理与复查', '巡护负责人', '确认问题去向，未完成的整改保留责任人和复查安排。', '巡护日志与跟踪意见',
             field('disposal', '处理方式', 'select', choices=('巡护日志归档', '跟踪整改', '整改复查通过', '补充核查')),
             field('follow_up', '处理与复查记录', required=False, hint='待办写责任人与时限，整改完成写复查依据'))),
    'pest': scene('森林病虫害监测预警', '发现林木健康异常或收到虫情监测线索', '病因核查、防治审核及成效复查意见',
        step('登记异常点位', '多模感知智能体', '结合多光谱影像、虫情、气象或现场记录标出疑似范围。', '林木健康异常线索',
             field('stand', '树种与林分'),
             field('symptoms', '异常点位、表现与观测来源'),
             field('affected_area', '疑似影响面积（公顷）', 'number', minimum=0, required=False)),
        step('核实异常原因', '森保技术人员', '对照树种分布、历次防治记录和现场调查，必要时送检。', '病因及检测依据',
             field('diagnosis', '专业判断', 'select', choices=('确认病虫害', '排除病虫害', '待检测')),
             field('evidence', '异常原因与调查或检测依据')),
        step('审核防治方案', '森保工程师', '核对扩散风险、调查分区与作业要求，确认是否防治。', '审核意见与复查安排',
             field('approval', '审核意见', 'select', choices=('同意防治', '补充调查', '继续监测', '无须防治')),
             field('risk', '扩散研判与重点区域', required=False, hint='结合虫情、气象和已确认点位，引用推演时注明模型来源'),
             field('plan', '防治措施、范围与验收要求', required=False),
             field('review_date', '计划复查日期', 'date', required=False)),
        step('归集作业和复测记录', '数据管理智能体', '关联实际作业、前后观测和现场调查，记录异常。', '防治履历与前后对照',
             field('work', '防治作业记录', required=False, hint='范围、时间、人员、设备、材料与异常'),
             field('recheck', '复查或补查记录', required=False, hint='记录前后变化，尚未复查请留空')),
        step('确认防治成效', '森保工程师', '核对专业意见，未达标时列明补充调查或处置安排。', '复查结论及后续任务',
             field('result', '复查结论', 'select', choices=('防治达标', '需补充防治', '继续调查', '持续监测', '排除病虫害')),
             field('opinion', '专业依据和后续安排'))),
    'wildlife': scene('生物多样性监测', '开展本底调查或跟踪物种活动与栖息地变化', '有效观测记录、物种复核与保护建议',
        step('归集观测资料', '数据管理智能体', '按点位、时段与来源关联原始影像、声音或调查记录。', '观测批次与证据',
             field('source', '观测来源', 'select', choices=('红外相机', '声音记录', '现场调查', '多源联合')),
             field('observed_at', '观测起始时间', 'datetime'),
             field('batch', '观测点位与原始记录编号'),
             field('count', '原始记录数（条）', 'number', minimum=1)),
        step('过滤干扰与重复', '多模感知智能体', '先剔除人类、家畜和无效资料，再从剩余记录中去重。', '有效观测记录数',
             field('invalid', '干扰和无效记录数（条）', 'number', minimum=0),
             field('duplicates', '剩余记录中重复数（条）', 'number', minimum=0),
             field('dedup_rule', '去重依据', required=False, hint='有重复时说明时间、点位与识别依据')),
        step('复核物种和栖息地', '物种调查人员', '对照影像或音频与历史观测，核实物种及活动区域。', '物种鉴别与栖息地记录',
             field('identification', '鉴别状态', 'select', choices=('确认物种', '待鉴定', '无有效记录')),
             field('species', '物种名称与鉴别证据', required=False),
             field('habitat', '活动时段与栖息地变化', required=False)),
        step('确认保护建议', '生态保护负责人', '核对重点物种和敏感时段，安排经营避让或持续监测。', '监测结论与管理建议',
             field('decision', '成果处理', 'select', choices=('纳入监测成果', '补充调查', '保留原始记录')),
             field('management', '管理建议与复测安排'))),
    'tending': scene('森林培育', '编制或调整小班经营方案', '小班培育措施、专业审核与作业安排',
        step('核对经营目标', '数据管理智能体', '对照小班档案和历史措施，明确本期目标。', '立地与经营依据',
             field('stand', '树种与立地条件'),
             field('goal', '本期培育目标'),
             field('history', '档案来源与历次措施')),
        step('校核生长指标', '多模感知智能体', '核对激光扫描、遥感或样地实测资料，统一调查时间和单位。', '小班调查因子',
             field('survey', '调查时间与资料来源'),
             field('height', '平均树高（米）', 'number', minimum=0, required=False),
             field('diameter', '平均胸径（厘米）', 'number', minimum=0, required=False),
             field('canopy', '郁闭度（0 至 1）', 'number', minimum=0, maximum=1, required=False)),
        step('比选培育措施', '业务智能体', '结合调查指标、经营目标和技术规程，说明方案取舍。', '备选措施与适用条件',
             field('measure', '建议方向', 'select', choices=('近自然培育', '大径材培育', '林分改造', '其他措施', '继续监测')),
             field('design', '具体措施与适用依据'),
             field('alternative', '其他方案与比较意见', required=False)),
        step('审核经营计划', '林业工程师', '确认是否纳入经营计划，明确作业分工和生长复测要求。', '计划审核与任务安排',
             field('approval', '专业审核', 'select', choices=('纳入经营计划', '补充调查', '调整方案', '继续监测')),
             field('assignment', '范围、分工与验收要求', required=False),
             field('monitoring', '后续复测或调整要求'))),
    'carbon': scene('碳汇计量', '取得同一计量范围两期专业碳储量成果', '两期碳储量差额、核算依据与专业复核意见',
        step('登记计量口径', '数据管理智能体', '核对计量边界、碳库和适用的方法，使用两期专业成果的同一总量单位。', '核算范围与参数出处',
             field('boundary', '计量边界与碳库范围'),
             field('method', '方法、模型版本与适用范围'),
             field('parameters', '模型参数与来源'),
             field('unit', '两期成果单位', 'select', choices=('吨碳', '吨二氧化碳当量'))),
        step('登记基期成果', '数据管理智能体', '对照基期资源调查、监测证据和专业计算报告。', '基期碳储量及出处',
             field('base_date', '基期调查日期', 'date'),
             field('base_stock', '基期碳储量（总量）', 'number', minimum=0),
             field('base_source', '基期成果编号与出处'),
             field('base_uncertainty', '基期不确定性说明', required=False)),
        step('登记本期成果', '数据管理智能体', '关联本期调查与经营活动，核对总量和调查日期。', '本期碳储量及出处',
             field('current_date', '本期调查日期', 'date'),
             field('current_stock', '本期碳储量（总量）', 'number', minimum=0),
             field('current_source', '本期成果编号与出处'),
             field('current_uncertainty', '本期不确定性说明', required=False)),
        step('核对口径并计算差额', '业务智能体', '仅对相同边界、碳库、单位及可比方法下的两期成果计算差额。', '可比性与碳储量变化',
             field('comparable', '两期口径', 'select', choices=('确认可比', '不可比', '资料不足')),
             field('comparison', '可比依据或差异说明')),
        step('复核计量成果', '碳计量审核人员', '核实来源、参数和不确定性，决定是否纳入监测材料。', '计量复核意见',
             field('decision', '处理意见', 'select', choices=('纳入监测材料', '补充资料', '退回复算')),
             field('opinion', '复核依据与后续要求'))),
}


def advise(code, index, values):
    """Review one step using validated form strings. No external actions."""
    if code not in PACK or not 0 <= index < len(PACK[code]['steps']):
        raise ValueError('请选择有效的业务和办理步骤。')
    missing = [f['label'] for node in PACK[code]['steps'][:index+1] for f in node['fields']
               if f['required'] and not values.get(f['key'])]
    if missing:
        return '请补充' + '、'.join(missing) + '。'

    if code == 'patrol':
        if index == 0:
            return f"巡护路线为{values['route']}，巡护分工为{values['team']}。优先核查历史问题点，标记无法覆盖的区段。"
        change, area = values['change'], values.get('area')
        if index == 1:
            if change == '未见变化' and (area or values.get('location')):
                raise ValueError('选择了未见变化，请核对图斑位置与面积或更改巡护发现。')
            if area and Decimal(area) <= 0:
                raise ValueError('已量测的图斑面积应大于零，尚未量测请留空。')
            if change == '发现疑似图斑':
                if not values.get('location'):
                    raise ValueError('请补充疑似图斑的位置与变化时段。')
                size = f'{area} 公顷' if area else '面积待量测'
                return f"疑似变化位于{values['location']}，{size}。请比对小班边界、作业批复和同期影像。"
            if change == '覆盖不足':
                return '巡护覆盖不足，需标明盲区并安排补查，暂不能排除变化。'
            return '已覆盖区域未见变化，建议核对历次问题点与批准作业记录。'
        if index == 2:
            check = values['comparison']
            action = {'与批复不符': '优先到场核对作业范围，保留界址和照片，暂不定性',
                      '疑似影像干扰': '对比不同时段影像，核实阴影和季节因素',
                      '资料不足': '补齐边界或批复资料，保留待核事项'}.get(check, '现场核实实际范围及变化原因')
            return f'档案比对结果为{check}。{action}。'
        finding = values['finding']
        if index == 3:
            return {'发现问题': '保留现场证据，交负责人核对处理要求，并明确整改责任和复查时限。',
                    '待补查': '现场证据不足，列明补查范围、责任人和反馈时限。',
                    '未发现问题': '记录排除依据，保留现场照片及档案比对结果。'}[finding]
        disposal = values['disposal']
        allowed = {'发现问题': ('跟踪整改', '整改复查通过'), '待补查': ('补充核查',), '未发现问题': ('巡护日志归档',)}
        if disposal not in allowed[finding]:
            raise ValueError(f"现场结论为{finding}，请选择{'或'.join(allowed[finding])}。")
        if disposal != '巡护日志归档' and not values.get('follow_up'):
            raise ValueError('请填写复查通过的依据，或待办事项的责任人与时限。')
        return f"现场核查{finding}，处理意见为{disposal}。{values.get('follow_up') or '保留巡护日志和现场证据。'}"

    if code == 'pest':
        if index == 0:
            area = values.get('affected_area')
            if area and Decimal(area) <= 0:
                raise ValueError('疑似影响面积须大于零，尚未测量请留空。')
            extent = f'疑似影响 {area} 公顷' if area else '影响范围待核实'
            return f"{values['stand']}出现异常，{extent}。建议结合虫情、气象与样本核查病因。"
        diagnosis = values['diagnosis']
        if index == 1:
            return {'确认病虫害': '结合已确认点位、林分及气象资料研判扩散风险，分区拟定措施并送审。',
                    '待检测': '病因待检测，补充采样或送检，暂不安排防治。',
                    '排除病虫害': '记录排除依据，跟踪其他致害因素，不安排病虫害防治。'}[diagnosis]
        approved = values['approval'] == '同意防治'
        if index == 2:
            if approved and diagnosis != '确认病虫害':
                raise ValueError('只有专业确认病虫害后才能同意防治。')
            if approved and not all(values.get(k) for k in ('risk', 'plan', 'review_date')):
                raise ValueError('同意防治前，请补齐扩散研判、防治方案和计划复查日期。')
            if diagnosis == '待检测' and values['approval'] == '无须防治':
                raise ValueError('病因待检测，请补充调查或继续监测。')
            if approved:
                return f"防治方案通过审核，计划于 {values['review_date']} 复查。请留存实施范围和前后观测资料。"
            return f"审核意见为{values['approval']}，请记录调查或跟踪情况，不安排防治。"
        if index == 3:
            if values.get('work') and not approved:
                raise ValueError('当前方案未批准防治，不能登记防治作业。')
            if diagnosis == '排除病虫害' and not values.get('recheck'):
                return '专业核查已排除病虫害，无防治作业。请保留调查依据，跟踪其他可能原因。'
            if approved and not values.get('work'):
                return '未登记实际作业，不能评价防治效果。请核查作业进度。'
            if not values.get('recheck'):
                return '尚无复查记录，需跟踪异常点并补充现场证据。'
            return '请结合复查记录和专业意见核对异常变化，保留补充调查或处置依据。'
        result = values['result']
        if result in ('防治达标', '需补充防治') and not (
                diagnosis == '确认病虫害' and approved and values.get('work') and values.get('recheck')):
            raise ValueError('评价防治成效须有已批准方案、实际作业和复查记录，资料不足请选择继续调查。')
        if result == '排除病虫害' and diagnosis != '排除病虫害':
            raise ValueError('该结论与专业判断不符，请继续调查并复核检测结果。')
        if result == '持续监测' and approved and not (values.get('work') and values.get('recheck')):
            raise ValueError('防治作业或复查记录不全，请选择继续调查并安排补查。')
        return f"专业复查意见为{result}。{values['opinion']}"

    if code == 'wildlife':
        counts = [Decimal(values.get(k, '0')) for k in ('count', 'invalid', 'duplicates')]
        if any(n != n.to_integral_value() for n in counts):
            raise ValueError('记录数必须是整数。')
        total, invalid, duplicates = map(int, counts)
        if index == 0:
            return f"本批{values['source']}共 {total} 条记录。先剔除无效资料，再按点位和时间去重。"
        retained = total - invalid - duplicates
        if retained < 0:
            raise ValueError('无效和重复记录合计超过原始记录数，请核对是否重复扣减。')
        if duplicates and not values.get('dedup_rule'):
            raise ValueError('请补充重复记录的判定依据。')
        summary = f'有效观测 {retained} 条，不能直接推算种群数量或活动频次。'
        if index == 1:
            return summary + ('请复核物种及其活动区域。' if retained else '请核查采集条件，必要时补测。')
        status = values['identification']
        if index == 2:
            if (retained == 0) != (status == '无有效记录'):
                raise ValueError(f'有效观测为 {retained} 条，请按实际数量选择鉴别状态。')
            if not retained and values.get('species'):
                raise ValueError('无有效记录，不能登记物种鉴别成果。')
            if status == '确认物种' and not values.get('species'):
                raise ValueError('确认物种需要名称与鉴别证据。')
            if status == '确认物种':
                return summary + '对照历史观测核实迁徙时段、栖息地变化及经营避让需求。'
            return f'{status}，建议补充采样或专业鉴别，暂不形成已确认物种名录。'
        if values['decision'] == '纳入监测成果' and status != '确认物种':
            raise ValueError('尚未确认物种，请补充调查或保留原始记录。')
        return f"{summary}{values['decision']}。{values['management']}"

    if code == 'tending':
        if index == 0:
            return f"结合{values['stand']}和历次措施，围绕“{values['goal']}”核对调查指标。"
        if index == 1:
            indicators = []
            for key, label, unit in (('height', '平均树高', '米'), ('diameter', '平均胸径', '厘米'), ('canopy', '郁闭度', '')):
                if value := values.get(key):
                    if key != 'canopy' and Decimal(value) <= 0:
                        raise ValueError(f'{label}须大于零，未测请留空。')
                    indicators.append(f'{label}{value}{unit}')
            if not indicators:
                raise ValueError('请至少登记一项实测树高、胸径或郁闭度。')
            return '、'.join(indicators) + '。请结合立地和技术规程比选措施。'
        measure = values['measure']
        if index == 2:
            return f"围绕“{values['goal']}”建议{measure}。{values['design']}。请专业人员复核适用条件。"
        approval = values['approval']
        if approval == '纳入经营计划':
            if measure == '继续监测':
                raise ValueError('当前建议为继续监测，请选择继续监测或调整方案。')
            if not values.get('assignment'):
                raise ValueError('纳入经营计划需明确作业范围、分工和验收要求。')
            return f"{measure}纳入经营计划。{values['assignment']}。后续安排为{values['monitoring']}。"
        return f"专业审核意见为{approval}，暂不安排作业。{values['monitoring']}"

    if index == 0:
        return f"计量范围为{values['boundary']}。请按{values['unit']}登记两期碳储量总量，核对模型和参数来源。"
    if index == 1:
        return f"基期 {values['base_date']} 登记碳储量 {values['base_stock']} {values['unit']}。请核对本期计量范围。"
    if values['current_date'] <= values['base_date']:
        raise ValueError('本期调查日期必须晚于基期调查日期。')
    if index == 2:
        return f"本期登记碳储量 {values['current_stock']} {values['unit']}。请先确认两期计量口径是否可比。"
    if values['comparable'] != '确认可比':
        if values.get('decision') == '纳入监测材料':
            raise ValueError('两期成果尚不可比，请补充依据或退回复算。')
        pending = '两期口径尚未确认可比，不计算差额。'
        if index == 4:
            return f"{pending}{values['decision']}。{values['opinion']}"
        return pending + '请核对边界、碳库、单位和模型参数。'
    incomplete = not all(values.get(k) for k in ('base_uncertainty', 'current_uncertainty'))
    if incomplete and values.get('decision') == '纳入监测材料':
        raise ValueError('两期不确定性说明不全，请先选择补充资料。')
    delta = Decimal(values['current_stock']) - Decimal(values['base_stock'])
    direction = f'增加 {delta:f}' if delta > 0 else f'减少 {-delta:f}' if delta < 0 else '变化 0'
    change = (f"{values['base_date']} 至 {values['current_date']}，碳储量{direction} {values['unit']}。"
              '仅为两期储量差额，不能作为核证减排量。')
    if index == 3:
        return change + ('请补齐两期不确定性说明。' if incomplete else '请复核两期不确定性。')
    return f"{change}{values['decision']}。{values['opinion']}"

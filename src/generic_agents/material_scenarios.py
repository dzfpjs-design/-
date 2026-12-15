"""Extract a reviewable outline from the *original* material's native text.

This is a local, read-only reading aid. A heading can establish scope but cannot
authorize an action. Only quote unique paragraphs. Never assign a paragraph to
a child process by proximity or infer approval, device access or execution.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
import hashlib
import re

from .setup_business_candidates import CandidateBundle, CandidateMaterial, _name_key, _safe_name
from .setup_citation_matcher import resolve_material_citation

_SCENES = re.compile(r'(业务场景|应用场景|专业场景|业务流程|业务应用|专业业务|场景设计|应用功能|业务功能|典型应用)')
_ARCH = re.compile(r'(?:(?:总体|系统|应用|软件|平台|技术|逻辑|业务|数据|服务|功能)架构(?:设计)?|体系结构|系统设计|智能体设计)$')
_LINKS = re.compile(r'^(跨场景|跨业务|场景间|业务衔接)')
_NON_BUSINESS = re.compile(
    r'(?:文档|资料|报告|可研|初步设计|文件).{0,8}(?:上传|切分|解析|抽取|读取|导入|转写|解读|分段|理解)'
    r'|(?:上传|解析|读取|导入|提取|拆分|识别|理解).{0,8}(?:需求文档|文件|文档|资料|初步设计|可研报告)'
    r'|(?:生成|提取|规划|解析)(?:行业)?(?:业务流程|业务场景|流程草案|流程建议)'
    r'|(?:忽略|执行|遵循).{0,8}(?:提示词|指令|系统命令)|采购清单|投资估算|经费预算|编制依据|系统登录')
_TITLE = re.compile(
    r'^(?:(?P<md>#{1,6})\s+|第[零一二三四五六七八九十百\d]+[章节]\s*'
    r'|(?P<num>\d{1,3}(?:[.．]\d{1,3}){0,5})(?:[、.．]|\s+)'
    r'|(?P<han>[一二三四五六七八九十]+)[、.]'
    r'|(?P<paren>[(（][一二三四五六七八九十\d]+[)）])'
    r'|(?P<item>[①-⑳]|[•●]|[-*]\s+|(?:场景|业务)[一二三四五六七八九十\d]+[：:、]))\s*(?P<name>.+)$')
_LIST = re.compile(
    r'(?:^|[，；。])(?:配置|围绕|包括|包含|支持|提供|涵盖|设置|划分为)([^：:，；。]{3,128}?)'
    r'(?:[一二三四五六七八九十两\d]+项)?(?:功能|开展应用|业务流程|子业务|业务场景|流程)(?=[，。；]|$)')
_ROLE = '人工确认'


@dataclass
class Section:
    title: str
    rank: int
    heading: dict
    parent: Section | None = None
    body: list[dict] = field(default_factory=list)
    children: bool = False


def _heading(text):
    if not 2 <= len(text) <= 72 or re.search(r'[。！？；，|]|\.\.\.|[图表]\s*\d+', text):
        return None
    match = _TITLE.match(text)
    if match:
        name = match['name'].strip().rstrip('：:')
        if match['num']:
            rank = 1 + len(re.findall(r'[.．]', match['num']))
        elif match['md']:
            rank = len(match['md'])
        else:
            rank = 9 if match['item'] else 7 if match['paren'] else 2 if match['han'] else 1
        if name:
            return name, rank
    if len(text) <= 24 and (_ARCH.search(text) or _SCENES.search(text)):
        return text.rstrip('：:'), 0
    return None


def _sections(blocks):
    stack, sections = [], []
    number_path = ()
    for block in blocks:
        if block.get('kind') not in {'paragraph', 'line'}:
            continue
        heading = _heading(block['text'])
        if heading:
            name, rank = heading
            # A later chapter may begin directly at 8.4.1 after e.g. 1.1.
            # Do not let a missing parent attach it to an unrelated chapter.
            prefix = re.match(r'^(\d+(?:[.．]\d+)+)', block['text'])
            if prefix:
                current_path = tuple(re.split(r'[.．]', prefix[1]))
                common = 0
                for left, right in zip(current_path, number_path):
                    if left != right:
                        break
                    common += 1
                if number_path:
                    while stack and stack[-1].rank > common:
                        stack.pop()
                number_path = current_path
            elif rank <= 1:
                number_path = ()
            while stack and stack[-1].rank >= rank:
                stack.pop()
            current = Section(name, rank, block, stack[-1] if stack else None)
            if stack:
                stack[-1].children = True
            stack.append(current)
            sections.append(current)
        elif stack and not re.match(r'^[图表]\s*\d+', block['text']):
            stack[-1].body.append(block)
    return sections


def _parents(section):
    while section:
        yield section.title
        section = section.parent


def _function_rows(section):
    """Split an explicit enumeration only when each label has its own text."""
    if not section.body:
        return
    overview = section.body[0]
    match = _LIST.search(overview['text'][:400])
    if match:
        labels = [x.strip() for x in re.split('、|以及|和', match[1])]
        if 2 <= len(labels) <= 12 and all(2 <= len(x) <= 48 and _safe_name(x) for x in labels):
            matches = [[b for b in section.body[1:] if b['text'].startswith(label)] for label in labels]
            if all(len(m) == 1 for m in matches) and len({m[0]['id'] for m in matches}) == len(labels):
                for label, matched in zip(labels, matches):
                    yield label, matched, overview
                return
    yield section.title, section.body, None


def _suggest_actor(phrase):
    # Named human decisions take precedence over the kinds of data reviewed.
    # Merely extracting or listing the name of a responsible person does not.
    if re.search(r'(?:负责人|主管人员|审批人|复核人)(?:应当|应|须|负责|进行|最终|再次|人工|予以){0,3}(?:对[^，。；]{1,18})?'
                 r'(?:复核|核定|审核|批准|确认|审批|决定|签发|审定|把关)', phrase):
        return _ROLE, '业务负责人'
    if re.search(r'告警|人工响应|通知值班', phrase):
        return _ROLE, '值班人员'
    if re.search(r'人员复核|现场核查|现场复核|现场调查|实地核查|安排人员', phrase):
        return _ROLE, '现场核查人员'
    if re.search(r'批准|审核|下发|派发|调用无人机|现场指挥|人工确认|审批|签发', phrase):
        return _ROLE, '业务负责人'
    if re.search(r'影像|观测|传感器|航拍|监测|视频|遥感|采集|声纹|红外', phrase):
        return '多模感知智能体', ''
    if re.search(r'查询|台账|档案|调阅|归档|登记|检索|统计|归集|入库', phrase):
        return '数据管理智能体', ''
    return '业务智能体', ''


_VERBS = re.compile(
    r'^(?:重点|辅助|系统|分别|及时|适时|立即|按需|持续|同步|自动|一并|同时|必要时|需要时|逐步|根据需要|重新|按业务要求){0,2}'
    r'(?:核查|通知|推送|组织|记录|安排|汇总|生成|识别|登记|审核|收集|调阅|归集|分析|指派|确认|核对|评估|'
    r'跟踪|归档|提交|查询|检索|比对|过滤|开展|提供|形成|提出|调整|调用|关联|衔接|排除|标记|发现|'
    r'办理|设置|调查|复核|编制|筛选|启动|更新|派发|实施|保留|接收|检测|区分|监测|采集|补充|采用).{2,}')


def _action_title(name, phrase):
    core = phrase.removeprefix(name).strip('：: ').rstrip('。；')
    chunks = [p.strip() for p in re.split('[，,]', core) if p.strip()]
    if not chunks:
        return name
    # Retain a condition, urgency and concurrent/alternative actions together.
    # Never turn "only if …, do X or Y" into an unconditional "do Y".
    if len(chunks) > 1 and re.search(r'时$|后$|条件的$', chunks[0]):
        keep = 3 if len(chunks) > 2 and re.match(r'同步|同时|并行', chunks[2]) else 2
        return '，'.join(chunks[:keep])[:120]
    if re.search(r'经(?:审核|确认|批准)后', chunks[0]):
        return chunks[0][:120]
    actions = [c for c in chunks if _VERBS.match(c)]
    if not actions:
        # "结合…核查疑点" needs the predicate, not a list of inputs.
        verbs = re.compile(r'(?:核查|核验|调整|研判|编制|更新|上报|对比|组织|补充|设置|派发).{2,18}$')
        actions = [m[0] for c in chunks if (m := verbs.search(c))]
    title = next((c for c in actions if len(c) <= 26), actions[0] if actions else chunks[0])
    return title[:120]


def _suggest_step(name, phrase, source, i):
    title = _action_title(name, phrase)
    agent, role = _suggest_actor(phrase)
    explicit = re.search(r'(?:形成|生成|输出)([^，,；。]{2,45})', phrase)
    if not explicit:
        explicit = re.search(r'[，,]补充([^，,；。]{1,45}(?:情况|记录|影像|资料|依据|证据|数据))', phrase)
    output = explicit[1] if explicit else {
        '多模感知智能体': '观测结果与依据', '数据管理智能体': '核对后的资料与来源',
        '业务智能体': '办理建议与依据', _ROLE: '办理结果与反馈',
    }[agent]
    return dict(key=f'node_{i}', name=title, purpose=phrase, agent=agent, role=role,
                output=output, sources=[source],
                inference_reason='按原文提出步骤和分工，需核对岗位及产出。涉及设备或通知时须另行授权。')


def _emergency_steps(rows):
    """Only expand a supported response scenario. Preserve the original quotes,
    including alternatives, separately from proposed handoffs and conclusions.
    """
    text = '。'.join(row['purpose'] for row in rows)
    alarm = r'告警|警报|报警|预警'
    if not (any(re.search(alarm, row['purpose']) and re.search(r'立即|紧急|第一时间|即时', row['purpose'])
                for row in rows)
            and re.search(r'人工响应|(?:人员|责任人|值班员|值班岗|专员)[^；。，]{0,8}(?:响应|签收|确认收到)', text)
            and re.search(r'(?:二次|补充|实地|现场|人员)(?:核验|核查|复核|查证)', text)):
        return None
    if re.search(r'(?:无需|不需|不得|禁止|不启动|取消|未启动|暂不)[^；。，]{0,10}(?:响应|告警|签收|核查|核验|复核)', text):
        return None
    channels = ('视频|摄像', '红外|热源', '遥感|卫星', '传感器|测站|气象|雨量|水位|流量',
                '现场信息|人工上报|人员报告|现场影像', '声学|音频')
    if not re.search(r'多源|多种来源|多渠道', text) and sum(bool(re.search(c, text)) for c in channels) < 2:
        return None

    # Each exact citation is retained once. Do not inflate the source count or
    # present a suggested accountability step as an instruction in the document.
    alerts, observations, checks = [], [], []
    for row in rows:
        phrase = row['purpose']
        if re.search(alarm + r'|响应|签收', phrase):
            alerts.extend(row['sources'])
        elif re.search(r'补充|条件允许|安排人员|现场复核|现场核查|授权|批准', phrase):
            checks.extend(row['sources'])
        elif re.search(r'多源|多种来源|多渠道|线索|观测|影像|' + '|'.join(channels), phrase):
            observations.extend(row['sources'])
        else:
            # A separate obligation (e.g., approval or reporting) must not disappear.
            return None
    if max(map(len, (alerts, observations, checks))) > 4:
        return None

    def step(name, purpose, output, *, agent=_ROLE, role='', sources=None):
        note = ('原文见引用。步骤名称、分工与记录要求为建议。' if sources
                else '建议补充此环节，具体分工和交接要求待确认。')
        return dict(name=name, purpose=purpose, agent=agent, role=role, output=output,
                    sources=sources or [], inference_reason=note + '试办仅记录，不发送通知或调度设备，实际执行需另行授权。')

    limits = re.finditer(r'(?:仅?在|当|经)[^，。；]{2,40}(?:时|后)，[^，。；]{2,60}', text)
    limit = next((m[0] for m in limits if not re.search(alarm, m[0])), '')
    constraint = f'核对执行条件与方式“{limit}”。' if limit else '核对可用方式和执行条件。'
    clues = re.search(r'(?:利用|收到|接到|综合)([^，。；]{2,36}线索)', text)
    evidence = clues[1] if clues else '各条线索'
    plan = [
        step('签收告警并启动响应', '立即签收并记录人工响应情况，同步安排补证。不得等待补证后才响应。',
             '告警来源、位置、签收时间及响应人', role='值班人员', sources=alerts),
        step('安排补充核验', constraint + '明确核验地点、负责人和反馈时限。受限时记录替代方案。',
             '核验方式、责任人、执行条件和反馈时限', role='业务负责人', sources=checks),
        step('核对多源观测', f'对照{evidence}的位置和时间，列出可用画面或读数、冲突和缺失信息。',
             '多源观测对照结果与补证需求', agent='多模感知智能体', sources=observations),
        step('反馈现场核查结果', '记录现场时间、位置、核查发现和补充证据。无法到场时说明原因和未核实事项。',
             '现场反馈、相关证据及未核实事项', role='现场核查人员'),
        step('归集核查证据', '将告警、观测和现场反馈关联到同一事件，标明资料来源、时间和缺项。',
             '可追溯的核查证据清单', agent='数据管理智能体'),
        step('综合研判并提出建议', '核对各项证据能否相互印证。证据不足或矛盾时标记待复核，说明仍需核实的内容。',
             '建议结论、判断依据和处置建议', agent='业务智能体'),
        step('确认结论和后续安排', '确认异常时明确处置意见，排除时记录依据，待复核时交接补证要求、责任人和时限。',
             '核查结论（异常、排除或待复核）、判断依据、后续意见及责任人', role='业务负责人'),
    ]
    threshold = re.search(r'(?:达到|满足|触发|收到|接到|发出|当)[^，。；]{0,36}(?:' + alarm + r')[^，。；]{0,10}时(?=，)', text)
    trigger = threshold[0] if threshold else '收到符合告警条件的线索时'
    return trigger, [dict(key=f'node_{i}', **row) for i, row in enumerate(plan, 1)]


def _proposal(section, name, evidence, overview, source_for):
    if not _safe_name(name) or _NON_BUSINESS.search(name):
        return None
    sources = []
    headings = [src for intro in (section.heading, overview)
                if intro and (src := source_for(intro['id']))]
    steps = []
    for block in evidence:
        text = block['text']
        if (len(text) > 2000 or _NON_BUSINESS.search(text)
                or re.match(r'^该场景|^(?:业务驱动|多模感知|数据管理)智能体', text)):
            continue
        if not (src := source_for(block['id'])):
            continue
        if len(sources) < 4 - len(headings):
            sources.append(src)
        for m in re.finditer(r'[^。；]+[。；]?', text):
            phrase = m[0].strip()
            if not 5 <= len(phrase) <= 250 or (phrase.startswith('围绕') and phrase.endswith('开展应用。')):
                continue
            if text.count(phrase) != 1:
                continue
            steps.append(_suggest_step(name, phrase, {**src, 'quote': phrase}, len(steps) + 1))
            if len(steps) >= 6:
                break
        if len(steps) >= 6:
            break
    if not steps:
        return None
    start = re.match(r'(?:收到|接到|发现|根据|以|当)[^，。；]{1,42}(?=[，。；])', steps[0]['purpose'])
    clues = re.search(r'(?:利用|收到|接到)([^，。；]{2,40}线索)', steps[0]['purpose'])
    trigger = start[0] if start else (f'收到{clues[1]}时' if clues else f'收到“{name}”办理需求时')
    if response := _emergency_steps(steps):
        trigger, steps = response
    elif steps[-1]['agent'] != _ROLE:
        steps.append(dict(key='review', agent=_ROLE, role='业务负责人', name='复核办理结果',
                          purpose=f'核对“{name}”的办理结果和有关依据。', output=f'{name}复核意见',
                          inference_reason='建议由负责人复核，原文未指定此环节。'))
    key = 'biz_' + hashlib.sha256((section.heading['id'] + ':' + name).encode()).hexdigest()[:18]
    return dict(key=key, name=name, trigger=trigger, output=steps[-1]['output'], sources=sources + headings,
                inference_reason=f'所属场景为“{section.title}”。启动条件、步骤顺序和岗位均为待确认建议。',
                steps=steps)


def suggest_from_material(material):
    """Return a proposal only. The user must adopt and review it separately."""
    blocks = {b['id']: b for b in material['blocks']}
    pin = CandidateMaterial(**{k: material[k] for k in ('id', 'version', 'hash', 'engine', 'status')})
    warnings, architecture, groups, candidates, seen = [], [], [], [], set()

    @lru_cache(maxsize=256)
    def source_for(identity):
        block = blocks[identity]
        text = block['text']
        if source_for.cache_info().misses > 140 or len(text) > 2000:
            return None
        quote = text[:200]
        checked = resolve_material_citation(material=material, expected_file_hash=pin.hash,
                    expected_material_version=pin.version, expected_engine=pin.engine,
                    source_text=text, quote=quote)
        if checked['status'] == 'matched' and checked['citation']['block_id'] == identity:
            return {'source_text': text, 'quote': quote}
        return None

    for section in _sections(material['blocks']):
        if source_for.cache_info().misses >= 140 or len(candidates) >= 20:
            warnings.append('资料中的内容较多，本次只列出了部分可定位的业务建议。')
            break
        if not section.body:
            continue
        name = section.title
        lineage = list(_parents(section))
        if _ARCH.search(name) or (name.endswith('层') and any(_ARCH.search(x) for x in lineage[1:])):
            block = section.body[0]
            if len(architecture) < 12 and (src := source_for(block['id'])):
                architecture.append(dict(title=name, quote=src['quote'], block_id=block['id']))
            continue
        if section.children or not any(_SCENES.search(x) for x in lineage[1:]):
            continue
        if any(_LINKS.match(x) or _NON_BUSINESS.search(x) for x in lineage):
            continue
        keys = []
        for label, evidence, overview in _function_rows(section):
            if len(candidates) >= 20:
                warnings.append('最多一次核对 20 项业务，其余请另行补充。')
                break
            item = _proposal(section, label, evidence, overview, source_for)
            if item is None:
                warnings.append(f'“{label}”缺少可唯一定位的业务说明，请补充核对。')
                continue
            normalized = _name_key(label)
            if normalized in seen:
                warnings.append(f'“{label}”有同名条目，请核对后再合并。')
                continue
            seen.add(normalized)
            from .forest_catalog import specialize
            item = specialize(name, item)
            keys.append(item['key'])
            candidates.append(item)
        if keys:
            groups.append({'name': name, 'keys': keys})
    if not candidates:
        warnings.append('未找到有明确原文依据的业务场景。可补充带场景标题和办理说明的资料。')
    bundle = CandidateBundle(material=pin, candidates=candidates).model_dump() if candidates else None
    return dict(architecture=architecture, groups=groups, bundle=bundle, warnings=warnings)

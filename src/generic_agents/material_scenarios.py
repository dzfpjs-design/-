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
    if steps[-1]['agent'] != _ROLE:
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
            keys.append(item['key'])
            candidates.append(item)
        if keys:
            groups.append({'name': name, 'keys': keys})
    if not candidates:
        warnings.append('未找到有明确原文依据的业务场景。可补充带场景标题和办理说明的资料。')
    bundle = CandidateBundle(material=pin, candidates=candidates).model_dump() if candidates else None
    return dict(architecture=architecture, groups=groups, bundle=bundle, warnings=warnings)

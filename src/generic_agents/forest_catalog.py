"""Forestry rules attach to identified source scenarios, never to a whole workspace."""
from functools import lru_cache
from fastapi import HTTPException

GROUPS = {
    '森林资源智能巡护与违法图斑监管': ('资源巡护', ('patrol',)),
    '森林防火协同防控': ('防火与灾害', ('risk', 'smoke', 'response', 'storm')),
    '森林病虫害监测预警': ('病虫害', ('pest',)),
    '生物多样性监测': ('生物多样性', ('wildlife',)),
    '森林经营与碳汇测算': ('经营与碳汇', ('tending', 'carbon')),
    '林业政务与林长制业务': ('林业政务', ('document', 'joint')),
    '造林种草作业': ('生产与装备', ('planting',)),
    '抚育采伐作业': ('生产与装备', ('harvest',)),
    '林果采收作业': ('生产与装备', ('fruit',)),
    '机械库与装备管理': ('生产与装备', ('equipment',)),
}
FOLLOW_UP = {
    'patrol': ('document', 'joint', 'patrol', 'planting', 'tending'), 'risk': ('patrol', 'smoke'),
    'smoke': ('response', 'patrol', 'smoke'), 'response': ('joint', 'document'),
    'storm': ('patrol', 'planting', 'equipment'), 'pest': ('pest', 'tending', 'joint'),
    'wildlife': ('wildlife', 'patrol'), 'tending': ('planting', 'harvest', 'carbon'),
    'carbon': ('tending', 'carbon'), 'document': ('joint', 'document'), 'joint': ('document', 'joint'),
    'planting': ('planting', 'patrol', 'equipment'), 'harvest': ('patrol', 'equipment'),
    'fruit': ('equipment', 'fruit'), 'equipment': ('equipment',),
}


@lru_cache(maxsize=1)
def registry():
    from . import forest_ecology, forest_operations, forest_response
    return {code: (definition, module.advise)
            for module in (forest_ecology, forest_operations, forest_response)
            for code, definition in module.PACK.items()}


def specialize(group, proposal):
    if group not in GROUPS or not proposal['sources']:
        return proposal
    for code in GROUPS[group][1]:
        if code == 'smoke':
            if proposal['name'] == '火情识别与二次核验' and len(proposal['steps']) == 7:
                for i, item in enumerate(proposal['steps']):
                    item['key'] = f'forest_smoke_{i}'
                return proposal
            continue
        spec = registry()[code][0]
        if proposal['name'] != spec['name']:
            continue
        # Keep the source paragraphs at business level. Inferred procedures
        # must not be quoted back to users as text from the original report.
        steps = [dict(key=f'forest_{code}_{i}', name=s['name'], purpose=s['purpose'],
                      agent=s['agent'], role=s['role'], output=s['output'], sources=[],
                      inference_reason='根据原文拟定，可按实际分工调整。')
                 for i, s in enumerate(spec['steps'])]
        return {**proposal, 'trigger': spec['trigger'], 'output': spec['output'], 'steps': steps}
    return proposal


def form_binding(flow):
    keys = [s.get('candidateKey') or '' for s in flow['steps']]
    if not any(key.startswith('forest_') for key in keys):
        return {}
    code = next(k.split('_')[1] for k in keys if k.startswith('forest_'))
    spec = registry().get(code)
    if not spec and code != 'smoke':
        return {}
    fields = [[] for _ in range(7)] if code == 'smoke' else [s['fields'] for s in spec[0]['steps']]
    expected = [f'forest_{code}_{i}' for i in range(len(fields))]
    # A custom branch can skip information the specialist rules need. Leave
    # the custom workflow fully editable and usable with plain note steps.
    if keys != expected or any(s.get('condition') or s.get('nextId') not in (
            None, '', 'auto', flow['steps'][i+1]['id'] if i+1 < len(keys) else 'end')
            for i, s in enumerate(flow['steps'])):
        return {'customized': True}
    title = next(name for name, (_, codes) in GROUPS.items() if code in codes)
    return {'sheet': {'code': code, 'revision': 1, 'group': GROUPS[title][0], 'topic': title,
                      'follow_up': list(FOLLOW_UP[code]), 'fields': fields}}

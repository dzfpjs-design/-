"""Immutable publication evidence. Runtime permissions always come from live grants."""
from sqlalchemy import select

from .contracts import digest
from .industry_automation import PRIOR_DAYS
from .models import Capability
from .setup_trial import _edges


def record_context(db, workspace, automation=None, observations=(), references=()):
    model = automation.reasoning_model_id if automation else None
    observed = [dict(entity=row.entity_id, source=row.source_id, extractor=row.extractor_id,
                     pin=row.data['pin'], kind=row.data['source'], metric=row.data['metric'],
                     threshold=row.data['threshold'], max_age_seconds=row.data['max_age_seconds'])
                for row in observations if row.bound]
    linked = [dict(source=row.source_id, version=row.source_version, pin=row.source_hash)
              for row in references if row.bound]
    identities = {item['source'] for item in observed + linked}
    identities.update(item['extractor'] for item in observed)
    if model:
        identities.add(model)
    # No endpoint, provider configuration, credentials or captured observations.
    resources = []
    if identities:
        for cap in db.scalars(select(Capability).where(
                Capability.workspace_id == workspace, Capability.id.in_(identities)).order_by(Capability.id)):
            policy = cap.data.get('data_policy') or {}
            resources.append(dict(id=cap.id, version=cap.version, pin=cap.content_hash,
                                  cloud_allowed=policy.get('cloud_allowed') is True,
                                  external_allowed=policy.get('external_allowed') is True))
    return dict(automation=automation.enabled if automation else True, model=model,
                observations=sorted(observed, key=digest), references=sorted(linked, key=digest),
                capabilities=resources, prior_days=PRIOR_DAYS)


def context_summary(snapshot):
    context = snapshot.get('publication', {}).get('context')
    if not context:
        return None  # Never project today's permissions into an older version.
    return dict(automation=context['automation'], model=bool(context['model']),
                observations=len(context['observations']), references=len(context['references']),
                prior_days=context['prior_days'])


def _steps(flow):
    steps = flow['steps']
    names = {s['id']: s['name'] for s in steps}
    edges = _edges(steps)
    for s in steps:
        key = s['id']

        def destination(choice):
            return names.get(edges[key, choice], '结束')

        branch = s.get('condition')
        routing = (f"若{branch}，转到{destination(True)}，否则转到{destination(False)}"
                   if branch else '转到' + destination(None))
        checks = [name for k, name in (('photo_required', '须上传照片'), ('independent_review', '独立审核'))
                  if s.get(k)]
        yield key, {'步骤': s['name'], '负责': s['role'], '流向': routing,
                    '要求': '、'.join(checks) or '无额外要求', '目的': s.get('purpose'), '输出': s['output']}


def compare(current, candidate):
    """Describe restoring candidate, without returning account or resource identifiers."""
    changes = []
    for key, label in [('name', '应用名称'), ('domain', '业务领域')]:
        if current[key] != candidate[key]:
            changes.append(f"{label}　{current[key]} → {candidate[key]}")
    roles = current['roles'].keys() | candidate['roles'].keys()
    for role in sorted(roles):
        if current['roles'].get(role) != candidate['roles'].get(role):
            changes.append('岗位调整　' + role)
    before = {b['key']: b for b in current['businesses']}
    after = {b['key']: b for b in candidate['businesses']}
    for key, old in before.items():
        if key not in after:
            changes.append('移除业务　' + old['name'])
    for key, flow in after.items():
        name = flow['name']
        if key not in before:
            changes.append('新增业务　' + name)
            continue
        old = before[key]
        start = len(changes)
        for k, label in [('name', '名称'), ('trigger', '触发条件'), ('output', '产出')]:
            if old[k] != flow[k]:
                changes.append(f'{name} · {label}　{old[k]} → {flow[k]}')
        if old.get('sheet') != flow.get('sheet'):
            changes.append(name + ' · 办理表单变更')
        previous, future = dict(_steps(old)), dict(_steps(flow))
        for identity, step in previous.items():
            if identity not in future:
                changes.append(name + ' · 移除步骤　' + step['步骤'])
        for identity, step in future.items():
            if identity not in previous:
                changes.append(name + ' · 新增步骤　' + '，'.join(step[k] for k in ('步骤','负责','流向','要求')))
                continue
            new = [f"{k}　{previous[identity][k] or '无'} → {v or '无'}"
                   for k, v in step.items() if previous[identity][k] != v]
            if new:
                changes.append(name + ' · ' + step['步骤'] + '\n' + '\n'.join(new))
        if len(changes) == start and old.get('review') != flow.get('review'):
            changes.append(name + ' · 流程已重新确认')
    if current['source'] != candidate['source']:
        changes.append('原文依据变更')
    return changes

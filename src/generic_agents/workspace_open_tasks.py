"""Read-only, workspace-scoped inbox. Never used to grant task access."""
from datetime import datetime

from sqlalchemy import DateTime, and_, case, cast, func, select
from sqlalchemy.dialects.postgresql import JSONPATH

from .models import InstanceRelease, Task


_CLOSED = ('workflow_completed', 'workflow_cancelled', 'workflow_stopped', 'approval_accepted')


def _signal_rank():
    # Only explicit levels in the original observation, never a title match.
    # A clue is not a verified incident or an instruction to dispatch anyone.
    anomalies = Task.data['perception_signal']['basis']['extracted']['anomalies']
    return case(
        (anomalies.contains([{'severity': 'critical'}]) |
         anomalies.contains([{'severity': 'urgent'}]) |
         anomalies.contains([{'severity': '紧急'}]), 3),
        (anomalies.contains([{'severity': 'high'}]) |
         anomalies.contains([{'severity': '较急'}]), 2),
        (anomalies.contains([{'severity': 'warning'}]), 1),
        else_=0,
    )


def _deadline(raw):
    if not raw:
        return None
    try:
        value = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return value if value.tzinfo is not None else None


def _stage_names(row, snapshot):
    """Use the task's own version, including parallel human nodes."""
    business = next((b for b in snapshot.get('businesses', []) if b.get('id') == row.business_id), None)
    if not business or row.status != 'workflow_waiting':
        return []
    steps = {s['id']: s for s in business['flow']['steps']}
    if row.current_step_id:
        ids = [row.current_step_id]
    else:
        plans = snapshot.get('semantic_runtime_plan') or {}
        binding = next((a['binding'] for a in plans.get('graph_adoptions', [])
                        if a['binding']['business_name'] == business['name']), {})
        ids = [n['source_step_id'] for n in binding.get('graph', {}).get('nodes', [])
               if n.get('kind') == 'human' and n.get('source_step_id') and n['id'] in row.ready_nodes]
    return [{'name': steps[s]['name'], 'role': steps[s].get('role') or steps[s].get('agent')}
            for s in dict.fromkeys(ids) if s in steps]


def open_task_page(db, principal, instance, business_id, offset, limit):
    rank = _signal_rank().label('signal_rank')
    deadline = Task.data['goal_spec']['deadline'].as_string()
    query = select(
        Task.id, Task.status, Task.title, Task.created_at, rank,
        Task.data['business_id'].as_string().label('business_id'),
        Task.data['business_name'].as_string().label('business_name'),
        Task.data['instance_release_id'].as_string().label('release_id'),
        Task.data['workflow_runtime']['current_step_id'].as_string().label('current_step_id'),
        func.jsonb_path_query_array(Task.data, cast(
            '$.graph_runtime.activations.* ? (@.status == "ready").node_id', JSONPATH
        )).label('ready_nodes'),
        deadline.label('deadline'),
    ).where(Task.workspace_id == principal.workspace_id,
            Task.data['instance_id'].as_string() == instance.id, Task.status.not_in(_CLOSED))
    if business_id:
        query = query.where(Task.data['business_id'].as_string() == business_id)
    query = query.order_by(rank.desc())
    # Older / unqualified goal strings must never block other work items.
    if db.get_bind().dialect.server_version_info >= (16,):
        valid = and_(deadline.op('~')(r'^\d{4}-\d\d-\d\dT.+(Z|[+-]\d\d:\d\d)$'),
                     func.pg_input_is_valid(deadline, 'timestamptz'))
        query = query.order_by(case((valid, cast(deadline, DateTime(timezone=True)))).asc().nulls_last())
    rows = db.execute(query.order_by(Task.created_at, Task.id).offset(offset).limit(limit + 1)).all()
    page = rows[:limit]
    # Read business definitions only for the frozen releases on this page.
    # Documents, evidence snapshots and input histories do not belong in a queue.
    versions = {}
    if page:
        snapshot = InstanceRelease.data['snapshot']
        columns = [InstanceRelease.id, snapshot['businesses'].label('businesses')]
        graphs = any(r.ready_nodes for r in page)
        if graphs:
            columns.append(snapshot['semantic_runtime_plan']['graph_adoptions'].label('adoptions'))
        for version in db.execute(select(*columns).where(
                InstanceRelease.workspace_id == principal.workspace_id, InstanceRelease.instance_id == instance.id,
                InstanceRelease.id.in_({r.release_id for r in page if r.release_id}))):
            versions[version.id] = {'businesses': version.businesses,
                                    'semantic_runtime_plan': {'graph_adoptions': version.adoptions if graphs else []}}
    items = []
    for row in page:
        try:
            stages = _stage_names(row, versions.get(row.release_id) or {})
        except (KeyError, TypeError, AttributeError):
            # Preserve visibility of tasks from legacy or incomplete releases.
            stages = []
        items.append(dict(id=row.id, title=row.title, status=row.status, instance_id=instance.id,
                          business_id=row.business_id, business_name=row.business_name,
                          instance_release_id=row.release_id, stages=stages,
                          signal_rank=row.signal_rank, deadline=_deadline(row.deadline), created_at=row.created_at))
    return dict(items=items, instance_id=instance.id, release_id=instance.active_release_id,
                offset=offset, business_id=business_id, has_more=len(rows) > limit)

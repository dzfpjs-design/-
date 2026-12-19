"""Read-only cross-check for the current, signed-in dispatch step.

Only the task's verified source bindings and the already checked aircraft
provider may contribute. A recommendation cannot authorize equipment actions.
"""
from datetime import datetime, timedelta
import re

from sqlalchemy import select

from .industry_automation import IndustryAlarm, settings_for
from .industry_observation import IndustryObservationGrant, read_observations
from .models import Capability, Observation, now


def _camera_name(description):
    # Only a short, human-facing label. Never render source URLs or credentials.
    clean = (description or '').strip()
    if (re.fullmatch(r'[一-鿿0-9]{1,20}(?:摄像头|监控点|摄像机|球机)', clean)
            and not re.search(r'密码|密钥|令牌|口令|账号|[0-9]{5}', clean)):
        return clean
    return '同一地块的摄像头'


def camera_labels(db, p, readings, frames):
    """Limit labels to photos the operator can actually open."""
    sources = {r['source_id'] for r in readings if r['observation_id'] in frames}
    if not sources:
        return {}
    return {c.id:_camera_name(c.data.get('description')) for c in db.scalars(
        select(Capability).where(Capability.workspace_id==p.workspace_id, Capability.id.in_(sources)))}


def waiting_cameras(db, p, app, task):
    from fastapi import HTTPException
    from .contracts import digest
    from .industry_camera import task_point
    from .industry_observation import _recipients
    from .industry_video import IndustryVideoWatch as Watch, _bound, consent_matches, eligible, models, permission
    from .industry_worker import _Authority
    from .map_access import require_evidence
    from .models import MediaChannel, MediaGateway
    from .services import scoped

    if not task.urgent or task.status not in ('pending','in_progress') or app.get(
            'active_release_id',task.release_id)!=task.release_id:
        return 0
    point = task_point(db,p,task)
    if not point:
        return 0
    key = digest([task.id,point['revision']])
    grant = IndustryObservationGrant
    watches = db.execute(select(Watch,grant).join(grant,grant.id==Watch.grant_id).where(
        grant.workspace_id==p.workspace_id, grant.app_id==task.app_id, grant.release_id==task.release_id,
        grant.bound.is_(True), Watch.workspace_id==p.workspace_id, Watch.enabled.is_(True),
        Watch.data['supplement_wait'][key].as_string().is_not(None))).all()
    if not watches:
        return 0
    try:
        require_evidence(db,p,None)
    except HTTPException as error:
        if error.status_code==403:
            return 0
        raise
    opt = settings_for(db,app,p.workspace_id)
    pins = models()
    seen = set()
    for watch, binding in watches:
        actor = _Authority(p.workspace_id,watch.actor_id)
        if (not _bound(watch,binding,opt,pins) or task.business_key not in _recipients(app,binding.data)
                or not eligible(db,actor,app,binding)):
            continue
        try:
            channel = scoped(db,MediaChannel,watch.channel_id,actor)
            proof = permission(db,actor,app,binding,channel,scoped(db,MediaGateway,channel.gateway_id,actor))
        except HTTPException:
            continue
        if consent_matches(watch,binding,proof):
            seen.add(watch.data['endpoint'])
    return len(seen)


def dispatch_advice(db, p, app, row, aircraft, *, outstanding):
    if app.get('execution') != 'agents' or not any(
        b['key'] == row.business_key and b.get('sheet', {}).get('code') == 'smoke' for b in app['businesses']
    ) or not settings_for(db, app, p.workspace_id).enabled:
        return None

    # The originating feed must not serve as its own second view, even when it
    # has delivered a new frame or has several extractors. Keep the identity
    # private, even if its grant is subsequently withdrawn.
    origin = db.execute(
        select(Observation.entity_id, Capability.namespace, Capability.name).select_from(Observation)
        .join(IndustryAlarm, IndustryAlarm.signal_id == Observation.id)
        .join(Capability, Capability.id == Observation.source_id)
        .where(IndustryAlarm.workspace_id == p.workspace_id, Observation.workspace_id == p.workspace_id,
               Capability.workspace_id == p.workspace_id, IndustryAlarm.release_id == row.release_id,
               IndustryAlarm.task_id == row.id)
        .order_by(IndustryAlarm.created_at, IndustryAlarm.id).limit(1)
    ).first()
    clock = now()
    views = read_observations(db, p, app, row, since=clock - timedelta(minutes=3))
    evidence, seen = [], set()
    candidates = []
    refresh = 30
    for item in views:
        if item.get('review_only'):
            continue
        if origin and item['entity_id'] != origin.entity_id:
            continue
        grant = db.get(IndustryObservationGrant, item['grant_id'])
        timestamp = datetime.fromisoformat(item['observed_at'])
        if not grant or timestamp < grant.enabled_at:
            continue
        source = db.get(Capability, item['source_id'])
        if not source or source.workspace_id != p.workspace_id:
            continue
        # One reading per registered feed, including all releases and extractors.
        # Different registrations can still point at a single physical camera.
        key = (source.namespace, source.name)
        if key in seen:
            continue
        seen.add(key)
        expires = timestamp + timedelta(seconds=min(180, grant.data['max_age_seconds']))
        refresh = min(refresh, max(1, int((expires - clock).total_seconds())))
        label = _camera_name(source.data.get('description')) if item['source'] == 'camera' else None
        entry = dict(name=label, text=item['summary'], at=item['observed_at'])
        evidence.append(entry)
        if not label:
            continue
        original = bool(origin and key == (origin.namespace, origin.name))
        entry.update(coverage=item['coverage'], basis=item['basis'], origin=original)
        if original or item.get('view_changed') or item.get('picture_issue') or not item['metric_ok']:
            continue
        # The list is already newest first. Prefer a checked sight line,
        # then alarms over other recent measurements of equal visibility.
        if item['coverage'] == 'inside':
            candidates.append((0 if item['verdict'] == 'alarm' else 1, entry))
        elif item['coverage'] == 'unknown' and item['verdict'] == 'alarm' and not grant.data.get('camera_view'):
            # Keep legacy uncalibrated alarms available for manual review.
            candidates.append((2, entry))

    candidates.sort(key=lambda pair: pair[0])
    priority = [entry for _, entry in candidates]
    evidence = priority + [entry for entry in evidence if entry not in priority]

    if outstanding or (aircraft and (aircraft.plan or aircraft.last_request_id) and aircraft.status != 'ended'):
        title, reason = '先核对飞行任务，人员同步核实', '已有飞行计划或请求，请核对设备回报。'
        if not aircraft:
            reason = '暂时无法确认设备状态，请核实已有请求，避免重复下发。'
        choice = 'pending'
    elif candidates:
        rank, preferred = candidates[0]
        reason = ('其他机位预计能看到事件位置，近 3 分钟报告异常，请核对原画面。',
                  '其他机位预计能看到事件位置，近 3 分钟有观测，请调阅原画面核实。',
                  '同一地块近 3 分钟有其他摄像头报告异常，视野待核实。')[rank]
        return dict(choice='camera', camera=preferred['name'], evidence=evidence[:4],
                    title='优先核对摄像头，安排人员到场', reason=reason), refresh
    elif aircraft and 'plan' in aircraft.actions and not aircraft.plan and not aircraft.last_request_id:
        title, reason = '建议无人机补查，人员同步核实', '缺少其他机位的有效佐证。可先规划航线，核对后再决定是否起飞。'
        choice = 'aircraft'
    else:
        title, reason = '优先安排人员现场核查', '暂无其他机位的有效佐证，也没有可规划的无人机。'
        choice = 'field'
    return dict(choice=choice, title=title, reason=reason, evidence=evidence[:4]), refresh

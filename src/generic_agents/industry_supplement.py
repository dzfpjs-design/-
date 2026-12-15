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
    preferred = None
    refresh = 30
    for item in views:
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
        evidence.append(dict(name=label, text=item['summary'], at=item['observed_at']))
        if (label and preferred is None and item['verdict'] == 'alarm'
                and (not origin or key != (origin.namespace, origin.name))):
            preferred = evidence[-1]

    if outstanding or (aircraft and (aircraft.plan or aircraft.last_request_id) and aircraft.status != 'ended'):
        title, reason = '先核对飞行任务，人员同步核实', '已有飞行计划或请求，请核对设备回报。'
        if not aircraft:
            reason = '暂时无法确认设备状态，请核实已有请求，避免重复下发。'
        choice = 'pending'
    elif preferred is not None:
        return dict(choice='camera', camera=preferred['name'], evidence=[preferred] + [
                    item for item in evidence if item is not preferred][:3],
                    title='优先核对摄像头，安排人员到场',
                    reason='同一地块近 3 分钟有摄像头报告异常，请核对机位和画面。'), refresh
    elif aircraft and 'plan' in aircraft.actions and not aircraft.plan and not aircraft.last_request_id:
        title, reason = '建议无人机补查，人员同步核实', '缺少其他机位的有效佐证。可先规划航线，核对后再决定是否起飞。'
        choice = 'aircraft'
    else:
        title, reason = '优先安排人员现场核查', '暂无其他机位的有效佐证，也没有可规划的无人机。'
        choice = 'field'
    return dict(choice=choice, title=title, reason=reason, evidence=evidence[:4]), refresh

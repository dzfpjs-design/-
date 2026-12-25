"""Case-scoped, re-authorized measurements and the evidence accepted at decision time."""
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import array

from .contracts import digest
from .industry_automation import IndustryAlarm, IndustryWork
from .industry_incidents import explicit_roots, is_smoke, reports_for
from .industry_observation import _KINDS, incident_readings
from .industry_task_models import IndustryIncident, IndustryTask
from .models import Audit, Event
from .observation_integrity import CHECK_ERRORS
from .services import audit
from .workspace_observation_intake import SCHEMA, validate_daily


_DECISION = 'industry.incident.evidence'


def _pin(item):
    return digest({k: item[k] for k in ('observation_id', 'input_hash', 'invocation_id',
                  'grant_id', 'binding', 'verdict', 'summary')})


def reasoning_records(db, row):
    # A previously signed reading is history, not a standing permission.
    # Preserve the human supplement but re-read all device votes through
    # current grants before another agent uses them in a recommendation.
    records = []
    for entry in row.history:
        if entry.get('method') == 'observations' and entry.get('findings'):
            supplied = db.scalar(select(IndustryWork.supplied).where(
                IndustryWork.workspace_id == row.workspace_id, IndustryWork.app_id == row.app_id,
                IndustryWork.task_id == row.id, IndustryWork.release_id == row.release_id,
                IndustryWork.step_id == entry['step_id']))
            entry = {**entry, 'findings': (supplied or {}).get('findings', {})}
        records.append(entry)
    return records


def _renewed_alerts(db, app, row):
    # A separate alarm after an all-clear still needs attention. Warn
    # the supervisor; do not make the second incident's evidence our own.
    if not any(r.get('findings', {}).get('field') == 'clear' for r in row.history):
        return []
    later = (
        IndustryTask.workspace_id == row.workspace_id, IndustryTask.app_id == row.app_id,
        IndustryTask.business_key == row.business_key,
        IndustryTask.subject == row.subject, IndustryTask.created_at > row.created_at,
        IndustryTask.release_id.in_([row.release_id, app.get('active_release_id') or row.release_id]))
    signals = db.execute(select(IndustryAlarm.task_id, IndustryAlarm.signal_id).join(
        IndustryTask, IndustryTask.id == IndustryAlarm.task_id).where(
        *later, IndustryAlarm.workspace_id == row.workspace_id, IndustryAlarm.release_id == IndustryTask.release_id)
        .order_by(IndustryAlarm.signal_id)).all()
    # Manual reports are append-only. Their count identifies a new revision
    # without borrowing a person's words, observations or votes from another case.
    count = func.jsonb_array_length(IndustryIncident.reports)
    reports = db.execute(select(IndustryIncident.task_id, count).join(
        IndustryTask, IndustryTask.id == IndustryIncident.task_id).where(
        *later, IndustryIncident.workspace_id == row.workspace_id, count > 0).order_by(IndustryIncident.task_id)).all()
    if not signals and not reports:
        return []
    roots = explicit_roots(db, row.workspace_id, row.app_id, {row.id, *(key for key, _ in signals + reports)})
    same = {key for key, ids in roots.items() if not roots[row.id] or not ids or ids & roots[row.id]}
    return ([signal for key, signal in signals if key in same]
            + [f'reports:{key}:{size}' for key, size in reports if key in same])


def evidence_basis(db, p, app, row, readings, *, renewed=None, revisions_at_close=None):
    """A daily receipt changes delivery status, not the identity or weight of a vote."""
    pins = {item['observation_id']: _pin(item) for item in readings}
    if renewed is None:
        renewed = _renewed_alerts(db, app, row)
    from .industry_fire import revisions
    links = revisions(db, p, app, row) if revisions_at_close is None else revisions_at_close
    if revisions_at_close is None:
        # Old decisions and archived display text retain their original pins.
        # A changed receipt time can alter the choices on an open task.
        arrivals = {v['observation_id']: v['thermal_received_at'] for v in readings
                    if v.get('context_alert') and v.get('thermal_received_at')}
        if arrivals:
            links['heat_receipts'] = digest(arrivals)
        gaps = {v['observation_id']: v['scan_gap'] for v in readings if v.get('scan_gap')}
        if gaps:
            links['scan_gaps'] = gaps
        # An open form from before the revision must not approve an outdated
        # corroboration even if both original observation receipts still match.
        if any(v.get('thermal_rechecked') and v.get('persistent') for v in readings):
            links['thermal_history'] = 'latest-per-pixel'
    from .fire_neighbor_review import revision
    extra = revision(db, row, pins)
    basis = digest({**({'neighbor_revision': extra} if extra else {}), **links, 'task': row.id, 'release': row.release_id, 'measurements': pins,
                    'reports': reports_for(db, row), 'renewed': renewed})
    return dict(token=basis, pins=pins, renewed=renewed, links=links)


def _receipt(db, row):
    if row.status == 'completed':
        return db.scalar(select(Audit.data).where(
            Audit.workspace_id == row.workspace_id, Audit.object_id == row.id,
            Audit.action == _DECISION))
    work = db.scalar(select(IndustryWork).where(
        IndustryWork.workspace_id == row.workspace_id, IndustryWork.task_id == row.id,
        IndustryWork.app_id == row.app_id, IndustryWork.release_id == row.release_id,
        IndustryWork.agent == '业务智能体', IndustryWork.state == 'complete').order_by(
            IndustryWork.finished_at.desc()).limit(1))
    return work.receipt.get('incident') if work else None


def _daily_status(db, p, readings):
    """Match the exact observation receipt and validate the immutable daily revision."""
    if not readings:
        return set(), set()
    lookup = {v['observation_id']: v for v in readings}
    receipts = {event.data['observation_id']: event.id for event in db.scalars(select(Event).where(
        Event.workspace_id == p.workspace_id, Event.status == 'received', Event.kind == 'observation.data',
        Event.idempotency_key == 'data:' + Event.data['observation_id'].as_string(),
        Event.data['observation_id'].as_string().in_(lookup.keys())))}
    reported = set()
    if receipts:
        sources = {v['source_id'] for v in readings}
        query = select(Event).where(
            Event.workspace_id == p.workspace_id, Event.kind == 'perception.daily',
            Event.status == 'received', Event.data['schema'].as_string() == SCHEMA,
            Event.data['source_id'].as_string().in_(sources),
            Event.data['processed_ids'].op('?|')(array(list(receipts)))).order_by(Event.created_at.desc())
        for revision in db.scalars(query):
            try:
                if not (receipts.keys() - reported).intersection(revision.data.get('processed_ids') or []):
                    continue
                daily = validate_daily(db, revision)
            except CHECK_ERRORS:
                continue
            for entry in daily['records']:
                key = entry['observation_id']
                if (key in receipts and entry['data_received'] and receipts[key] == entry['ack_event_id']
                        and entry['input_hash'] == lookup[key]['input_hash']
                        and daily['source_id'] == lookup[key]['source_id']):
                    reported.add(key)
            if reported == receipts.keys():
                break
    return receipts.keys(), reported


def _check(db, p, app, row):
    previous = _receipt(db, row)
    closed = row.status == 'completed'
    pins = (previous or {}).get('pins', {})
    # Never backfill an archive with newer observations of the same place.
    views = incident_readings(db, p, app, row, recorded=list(pins) if closed else None,
                              legacy_footprint=closed and 'thermal_geometry' not in (previous or {}))
    if closed:
        views = [v for v in views if pins.get(v['observation_id']) == _pin(v)]
        gaps = (previous or {}).get('links', {}).get('scan_gaps', {})
        for view in views:
            gap = gaps.get(view['observation_id'])
            if gap:
                view.update(thermal_rechecked=True, scan_gap=gap)
    current = evidence_basis(db, p, app, row, views,
        renewed=(previous or {}).get('renewed', []) if closed else None,
        revisions_at_close=(previous or {}).get('links', {}) if closed else None)
    changed = bool(previous and previous['token'] != current['token'])
    return current, views, changed


def _conflict(readings, records, basis):
    from .fire_fusion import disagreement
    return disagreement(readings, records, basis['links'].get('aircraft'), basis['renewed'])


def verify_decision(db, p, app, row, body):
    if (not is_smoke(app, row.business_key) or body.action != 'advance' or
            app['coordination'][row.business_key].get(row.current_step_id) != 'decide'):
        return
    current, readings, changed = _check(db, p, app, row)
    conflict = _conflict(readings, reasoning_records(db, row), current)
    # Never substitute a new digest on retry, even for a legacy client.
    if body.evidence_token != current['token']:
        if changed or body.evidence_token:
            raise HTTPException(409, '观测或上报内容已变化，请刷新核对后再提交处置决定。')
        if conflict:
            raise HTTPException(409, '核查结果有分歧，请核对观测和现场反馈后再提交。')
    from .industry_fire import instruction
    plan = instruction(db, p, app, row, readings, conflict, changed, current)
    if plan and body.evidence_token != current['token']:
        raise HTTPException(409, '请刷新并核对最新警情。')
    action = 'industry.fire.followup' if body.fire_action in ('recheck','respond') else _DECISION
    audit(db, p, action, row.id, {**current, 'changed': changed, 'conflict': conflict, 'thermal_geometry':'ahi-native-1'})
    return plan


def _mark_camera_pair(items, readings, photos, alarms, origin):
    """Mark the first and latest authenticated photos, never a substitute for a missing endpoint."""
    from datetime import datetime

    if len(alarms) < 2 or origin not in alarms or any(i.get('supplement') for i in items):
        return
    pairs = [(item, reading) for item, reading in zip(items, readings, strict=True)
             if reading['observation_id'] in alarms]
    if (len(pairs) != len(alarms)
            or {r['observation_id'] for _,r in pairs} != alarms):
        return
    camera = [(i,r) for i,r in pairs if r['source']=='camera']
    if len(camera)<2:
        return
    points = {}
    source = None
    for item, reading in camera:
        key = reading['observation_id']
        photo = photos.get(key) or {}
        identity = tuple(reading.get(name) for name in ('source_id','entity_id','grant_id','grant_version'))
        if (not all(v is not None for v in identity) or (source is not None and identity!=source)
                or item.get('frame')!=key or not item.get('smoke_regions') or not photo.get('sha')
                or reading.get('review_only') or reading.get('view_changed') or reading.get('signal_missing')
                or reading.get('picture_issue') or photo.get('signal_missing')):
            return
        source = identity
        try:
            stamp = datetime.fromisoformat(reading['observed_at'])
        except (KeyError,TypeError,ValueError):
            return
        if stamp.utcoffset() is None or stamp in points:
            return
        points[stamp]=item
    first, latest = points[min(points)], points[max(points)]
    if first['frame']!=origin or photos[origin]['sha']==photos[latest['frame']]['sha']:
        return
    first['same_camera_pair'] = latest['same_camera_pair'] = True
    for index, stamp in enumerate(sorted(points), 1):
        points[stamp]['same_camera_order'] = index


def attach_evidence(db, p, app, row, result):
    if not is_smoke(app, row.business_key):
        return result
    basis, readings, changed = _check(db, p, app, row)
    receipt, daily = _daily_status(db, p, readings)
    alarm_ids = set(db.scalars(select(IndustryAlarm.signal_id).where(
        IndustryAlarm.workspace_id == p.workspace_id, IndustryAlarm.release_id == row.release_id,
        IndustryAlarm.task_id == row.id)))
    from .industry_camera_reports import references
    from .fire_alarm_areas import display as alarm_areas
    frames = references(db, p, row, readings)
    from .industry_supplement import camera_labels, waiting_cameras
    names = camera_labels(db,p,readings,frames)
    opening = db.scalar(select(Audit.data).where(
        Audit.workspace_id==p.workspace_id, Audit.object_id==row.id,
        Audit.action=='industry.alert.created').limit(1)) if alarm_ids else None
    origin = (opening or {}).get('signal_id')
    def camera_time(reference):
        stamp = reference.get('camera_received_at')
        return {'camera_received_at':stamp} if stamp else {}

    from .fire_incident_infrared import windows
    from .industry_camera import task_point
    infrared = windows(db, p, readings)
    location = task_point(db,p,row) if infrared else None
    items = []
    for value in readings:
        key = value['observation_id']
        context=(value.get('context') or {}).get('kind')
        use={'weather':'气象参考','thermal':'热源线索' if value.get('context_alert') else '卫星参考',
             'gap':'需补充观测'}.get(context)
        if value.get('signal_missing') or value.get('view_changed') or value.get('picture_issue'):
            use = '需补充观测'
        if value.get('review_only'):
            use = '仅供回顾'
        origin_time = value.get('satellite_received_at')
        # Preserve the observation signed by _pin, including its original
        # assessment. Only its current display reflects subsequent scans.
        summary = value['summary'].split('：', 1)[-1]
        if value.get('thermal_rechecked'):
            if '热异常待复测' in summary:
                summary = summary.replace('热异常待复测', '曾发现热异常')
            else:
                summary = '此前' + summary.removeprefix('核查期间')
            if value.get('scan_gap'):
                summary = value['scan_gap']['reason'] + '，' + summary
            use = '先前热源线索'
        elif value.get('thermal_update') and not summary.startswith('复测'):
            summary = '复测' + summary.replace('像元质量存疑', '结果存疑')
        items.append(dict(**({'satellite_received_at':origin_time} if origin_time else {}),
                          **({'thermal_received_at':value['thermal_received_at']}
                             if value.get('thermal_received_at') else {}),
                          **({'infrared':infrared[key].label(location)} if key in infrared else {}),
                          **({'use':use} if use else {}),**({'frame':key, 'coverage':value.get('coverage'), 'basis':value.get('basis'),
                               **camera_time(frames[key]),
                               **({'camera_name':names[value['source_id']]} if value['source_id'] in names else {}),
                               **({'supplement':True} if frames[key].get('supplement') else {}),
                               **({'review_only':value['review_only']} if value.get('review_only') else {}),
                               **({'picture_issue':value['picture_issue']} if value.get('picture_issue') else {}),
                               **(alarm_areas(db, p, app, value, frames[key]) if key in alarm_ids else {}),
                               **({'origin': True} if key == origin and key in alarm_ids else {}),
                               **({'assessment': frames[key]['assessment']} if frames[key].get('assessment') else {})}
                             if key in frames else {}), source={'weather':'火场气象','thermal':'卫星热红外','gap':'卫星热红外'}.get(
                                 context,_KINDS[value['source']]), summary=summary,
                          observed_at=value['observed_at'], verdict=value['verdict'],
                          mode='人工启动' if value['startup_mode'] == 'manual' else '自动采集',
                          received=key in receipt, daily=key in daily, triggered=key in alarm_ids))
    if not changed:
        _mark_camera_pair(items, readings, frames, alarm_ids, origin)
        from .fire_before_alarm import _allowed, attach
        if p.role == 'admin' and _allowed(p,app,row):
            from .fire_hint_history import single_area
            for item in items:
                if single_area(item):
                    item['can_compare_days'] = True
        attach(db, p, app, row, items, readings, frames, alarm_ids)
    records = reasoning_records(db, row)
    conflict = _conflict(readings, records, basis)
    messages = []
    if basis['renewed']:
        messages.append('同一地点再次报警，已另行接警，请一并核对。')
    if changed:
        if row.status == 'completed':
            messages.append('部分原观测目前无法核对。')
        else:
            messages.append('综合研判后依据发生变化，请核对最新资料。')
            if result.get('coordination'):
                result['coordination']['advice'] = '建议 · 待复核。' + messages[-1]
    closed = row.status == 'completed' and row.history and row.history[-1].get('fire_action')
    if closed and result.get('coordination'):
        result['coordination']['advice'] = ('已完成应急处置和现场复查。' if closed == 'finish'
                                            else '已核对现场反馈，排除本次警情。')
    if conflict:
        messages.append('原观测与现场反馈曾有分歧，已复核。' if closed else
                        '观测或现场反馈不一致，请比对时间、位置和覆盖范围。')
    result['incident_evidence'] = dict(items=items, total=len(items), conflict=conflict, changed=changed,
                                       token=basis['token'], message=''.join(messages))
    from .fire_neighbor_review import attach as attach_neighbors
    attach_neighbors(db, p, app, row, result)
    if waiting := waiting_cameras(db,p,app,row):
        result['incident_evidence']['supplement_waiting'] = waiting
    if opening and origin in alarm_ids and opening.get('app_id') == row.app_id:
        from .fire_camera_pairs import attach_pairs
        attach_pairs(db, p, app, row, result['incident_evidence'], origin in frames)
        notice = {
            'outside_view': '已有事件的位置超出视野，请单独核查这次警报。',
            'blocked_view': '该机位的监测方向有遮挡，请从其他机位或现场核查。',
            'other_camera': '另一机位也有报警，请核实是否为同一火情。',
            'different_region': '同一摄像头在画面另一处发现疑似烟雾，请单独核查。',
            'earlier_region': '这张画面拍摄较早，疑似烟雾出现在另一处，请单独核查。',
            'changed_view': '报警时无法确认原监测区域，请调看其他机位或安排现场核查。',
        }.get(opening.get('association'))
        if notice:
            result['incident_evidence']['location_notice'] = notice
    from .fire_notice import history
    if not closed and not changed and len(alarm_ids)>1:
        # Never add expired reports to readings, counters, decisions or learning.
        from .fire_poll_area import attach_history
        attach_history(db,p,app,row,result['incident_evidence'],alarm_ids,origin,frames)
    delayed=history(db,p,app,row)
    if delayed:
        allowed=references(db,p,row,delayed)
        result['incident_evidence']['late_frames']=[dict(frame=v['observation_id'],
            observed_at=v['observed_at'],delayed=True, **camera_time(allowed[v['observation_id']]),
            summary=('报警时未收到现场画面，请立即重新核查现场。'
                     if allowed[v['observation_id']].get('signal_missing') else '请立即重新核查现场。'))
            for v in delayed if v['observation_id'] in allowed]
    from .fire_fusion import combine
    from .fire_source_review import channels
    if row.status != 'completed' and (images := basis['links'].get('aircraft', {}).get('images')):
        result['incident_evidence']['flight_images'] = images
    if not closed:
        flight = basis['links'].get('aircraft')
        fusion = combine(readings,records,flight,has_location=bool(basis['links'].get('location')),
                         renewed=basis['renewed'])
        if fusion:
            fusion['channels'] = channels(readings,records,flight,fusion['sources'])
            result['incident_evidence']['fusion'] = fusion
    from .industry_fire import instruction
    from .fire_area_dispatch import attach as attach_locations
    attach_locations(db,p,app,row,result,frames,changed)
    if plan := instruction(db, p, app, row, readings, conflict, changed, basis):
        result['incident_evidence']['fire'] = plan
        if result.get('coordination') and result['coordination']['stage'] == 'decide':
            result['coordination']['advice'] = plan['title'] + '。' + plan['reason']
    return result

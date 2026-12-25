"""Local fire decision support. A measurement may add context without casting a vote."""
from datetime import datetime, timedelta
from math import asin, cos, isfinite, radians, sin, sqrt

from .contracts import digest
from .fire_thermal import fixed_overlap_review
from .industry_camera import task_point

CONTEXT = {'thermal_anomaly': 'satellite', 'fire_weather': 'sensor'}
_QUALITY = {'missing': '卫星缺测', 'possibly_obscured': '可能有云层遮挡',
            'insufficient_background': '背景像元不足', 'fixed_source': '邻近固定热源',
            'twilight': '晨昏交界', 'suspect': '像元质量存疑'}
_NAMES = {'camera':'摄像头', 'sensor':'烟雾传感器', 'satellite':'遥感观测'}


def _number(v, a, b):
    return type(v) in (float,int) and a <= v <= b and isfinite(v)


def _distance(point, lat, lon):
    a, b = radians(lat - point['lat']), radians(lon - point['lon'])
    return 12742000*asin(sqrt(min(1, sin(a/2)**2 + cos(radians(lat))*cos(radians(point['lat']))*sin(b/2)**2)))


def project(metric, attributes, observed_at):
    """Whitelist flat fields. Never copy arbitrary sensor contents to an assessment."""
    if metric == 'fire_weather':
        wind, humidity, rain = (attributes.get(k) for k in ('wind_m_s','humidity_pct','rain_mm'))
        if (_number(wind,0,150) and _number(humidity,0,100)
                and (rain is None or _number(rain,0,3000))):
            label = f'风速 {wind:g} 米/秒，相对湿度 {humidity:g}%'
            if rain is not None:
                label += f'，降水 {rain:g} 毫米'
            facts = dict(kind='weather', text=label, elevated=wind>=8 or humidity<=35)
            # Optional, co-timed station reading in metres. Never infer it from
            # humidity, veto an alarm, or imply a camera's viewing distance.
            visibility = attributes.get('visibility_m')
            if _number(visibility,0,200000):
                facts['text'] = f'气象站能见度 {visibility:g} 米，{label}'
                facts['low_visibility'] = visibility < 1000
            return facts
        return None
    try:
        stamp = datetime.fromisoformat(attributes['observed_at'])
    except (KeyError,TypeError,ValueError):
        return None
    if not stamp.tzinfo or abs(stamp-observed_at)>timedelta(seconds=1):
        return None
    quality = attributes.get('quality')
    if not isinstance(quality,str):
        return None
    # A contradictory uploaded classification can support neither an
    # anomaly nor an all-clear. Never coerce numeric or string mask flags.
    if quality == 'usable':
        cloud, water = (attributes.get(key, False) for key in ('cloud_masked', 'water_masked'))
        if cloud is True:
            quality = 'possibly_obscured'
        elif cloud is not False or water is not False:
            quality = 'suspect'
    if metric == 'thermal_anomaly' and quality == 'fixed_source' and fixed_overlap_review(attributes, stamp):
        return dict(kind='gap', fixed_review=True, text='邻近固定热源，双波段相对周边明显升温，需补充观测',
                    lat=attributes['latitude'], lon=attributes['longitude'], radius=attributes['uncertainty_m'])
    lat,lon,radius = (attributes.get(k) for k in ('latitude','longitude','uncertainty_m'))
    located = _number(lat,-90,90) and _number(lon,-180,180) and _number(radius,1,10000)
    if quality in _QUALITY:
        gap = dict(kind='gap',text=_QUALITY[quality]+'，需补充观测')
        if located:
            gap.update(lat=lat, lon=lon, radius=radius)
        return gap
    if quality != 'usable':
        return None
    anomaly, consecutive = attributes.get('anomaly'), attributes.get('consecutive')
    if (not located
            or type(anomaly) is not bool or type(consecutive) is not int or consecutive<0
            or anomaly != (consecutive>0) or attributes.get('persistent') is not (consecutive>=3)):
        return None
    result = '未发现热异常，仍需核查地面情况'
    if anomaly:
        result = f'连续 {consecutive} 次热异常' if consecutive>=3 else '热异常待复测'
    return dict(kind='thermal', text=result, lat=lat,lon=lon,radius=radius,
                persistent=consecutive>=3, anomaly=anomaly)


def relate(item, point, task, *, followup=False, native_pixel=None):
    facts = item.get('context')
    if not facts:
        return
    kind=facts['kind']
    label=facts['text']
    stamp=datetime.fromisoformat(item['observed_at'])
    within=abs((stamp-task.created_at).total_seconds())<=900
    if not within and not followup:
        item['context_scope']='earlier'
        label='与接警相隔超过 15 分钟，仅供回顾'
    elif kind=='thermal' or facts.get('fixed_review') or (followup and 'lat' in facts):
        if not point:
            item['context_scope']='unlocated'
            label+='，待确认现场位置'
        else:
            distance=_distance(point, facts['lat'], facts['lon'])
            from .fire_infrared import CENTER, event_cell
            # A circumscribing radius includes corners of other AHI cells.
            # Preserve the lead for human review without giving it a site vote.
            if native_pixel is not None and event_cell(native_pixel,point) != CENTER:
                item['context_scope']='other_cell'
                prefix = '监测点疑有热异常，' if facts.get('anomaly') or facts.get('fixed_review') else '监测点'
                label = prefix+'与事件位置不在同一像元，需另行核查'
            elif distance>facts['radius']:
                item['context_scope']='outside'
                label='热红外像元未覆盖已确认位置'
            else:
                item['context_scope']='inside'
                label+=f"。距像元中心约 {distance:.0f} 米，足迹半径约 {facts['radius']:.0f} 米"
                if facts.get('fixed_review'):
                    item['context_alert']=True
                elif facts.get('anomaly'):
                    # Keep separate from the smoke threshold. This can request
                    # renewed verification, never confirm or clear a fire.
                    item['context_alert']=True
                    item['persistent']=facts['persistent']
                elif followup:
                    # Include only if a valid, earlier heat lead is found in
                    # this same footprint. A gap never clears a prior alert.
                    item['thermal_update'] = True
                    label = '复测' + label.replace('像元质量存疑', '结果存疑')
    elif kind=='weather':
        item['exposure']=facts['elevated']
        if facts.get('low_visibility'):
            item['low_visibility']=True
    if followup and item.get('context_alert'):
        # Later observations must not count as simultaneous with the
        # opening alarm, even if three successive passes agree.
        item['thermal_followup'] = True
        label = '核查期间' + label
    elif item.get('context_alert'):
        # Preserve the observation clock, pixel sequence and signed summary.
        # A product acquired inside intake may reach the desk much later.
        from .industry_incidents import MERGE_WINDOW
        received = heat_receipt(item)
        if received and received >= task.created_at + MERGE_WINDOW:
            item['thermal_late'] = True
    item['summary']=('气象' if kind=='weather' else '卫星')+'：'+label


def _receipt_time(value):
    try:
        stamp = datetime.fromisoformat(value)
        return stamp if stamp.tzinfo else None
    except (ValueError, TypeError, OverflowError):
        return None


def heat_receipt(item):
    return _receipt_time(item.get('thermal_received_at') or item.get('satellite_received_at'))


def heat_after(item, signed):
    if not item.get('context_alert'):
        return False
    observed = datetime.fromisoformat(item['observed_at'])
    return not signed or max(observed, heat_receipt(item) or observed) > signed


def _flight_clock(value, receipts, opened):
    """Separate route alignment, report timing and an earlier in-flight alarm."""
    from .industry_incidents import MERGE_WINDOW
    at = _receipt_time(value.get('at'))
    period = ('unverified' if not at or at < opened else
              'followup' if at >= opened + MERGE_WINDOW else 'intake')
    result = dict(period=period)
    if value.get('prior_alarm'):
        result['prior_alarm'] = True
        prior = _receipt_time(value.get('prior_at'))
        if (at and prior and opened <= prior <= at and value.get('prior_receipt') and value['prior_receipt'] in receipts
                and value['prior_receipt'] != value['receipt']):
            result['prior_at'] = value['prior_at']
    return result


def alarm_report_time(flight):
    """A later landing report is not the time of the alarm it refers to."""
    if not flight or flight.get('superseded') or flight.get('period')=='unverified':
        return None
    if flight['verdict']=='alarm':
        return _receipt_time(flight.get('at'))
    if flight.get('prior_alarm'):
        return _receipt_time(flight.get('prior_at'))


def aircraft(db, p, app, row):
    from .industry_aircraft_gateway import _allowed, _link, _options, _orders
    link=_link(db,p,app)
    if not link or not link.enabled or app.get('active_release_id',row.release_id)!=row.release_id:
        return None
    order=db.scalar(_orders(link).filter_by(task_id=row.id))
    if not order or not (value:=order.data.get('flight_observation')):
        return None
    service=_options(p,app).get(link.data['service'])
    if (value['revision']!=link.revision or not _allowed(db,app,link,service) or order.data['pin']!=service.pin
            or value['receipt'] not in order.data['receipts']):
        return None
    from .industry_automation import settings_for
    revision = settings_for(db, app, link.workspace_id).revision
    if order.data.get('airborne_automation', order.data.get('automation')) != revision:
        # A new return/finish command can update the order's current settings.
        # Keep the takeoff scope fixed even if the same gateway is enabled again.
        return dict(verdict='unknown', at=value['at'], aligned=False, superseded=True,
                    pin=digest([value, 'superseded', revision]))
    point=task_point(db,p,row)
    aligned=bool(point and order.data.get('manifest') and
                 digest([point,order.data['manifest']])==value['route'])
    flight = dict(verdict=value['finding'], at=value['at'], aligned=aligned,
                  pin=digest([value,aligned]), **_flight_clock(value,order.data['receipts'],row.created_at))
    if aligned and value.get('images') and service.paired_images and row.status != 'completed':
        from .fire_aircraft_pair import summary
        flight['images'] = summary(db, order, service)
    return flight


def disagreement(readings, records, flight, renewed=False):
    """One conflict rule for the operator, the agent and the decision transaction."""
    from .industry_reasoning import _summary
    values, stats = _summary(dict(observations=readings,records=records))
    aerial = flight and not flight.get('superseded') and (
        flight['verdict']=='alarm' or flight.get('prior_alarm'))
    context = any(r.get('context_alert') for r in readings) or aerial
    # A negative camera or sensor report can also disagree with a heat
    # lead or an aircraft alarm. Neither one cancels the other.
    return bool(stats['conflict'] or renewed or (context and 'clear' in values.values()))


def combine(readings, records, flight, *, has_location, renewed=False):
    """Group by modality, screen spatial conflicts, never count weather as fire."""
    reasons=[]
    # A remote-sensing flag and a persistent hot pixel can both come
    # from one satellite. Count by modality, not by display label.
    votes = {}
    weak=False
    missing=False
    changed=False
    limited=False
    weather=False
    visibility_limited=False
    satellite=False
    fixed_review=False
    current_followup=False
    late_heat=False
    updates=[]
    advisory=False
    for item in readings:
        if item.get('review_only'):
            continue
        if item.get('picture_issue'):
            limited=True
            weak |= item.get('verdict')=='alarm'
            continue
        if item.get('signal_missing'):
            missing=True
            continue
        if item.get('view_changed') or item.get('view_unverified'):
            changed=True
            weak |= item.get('verdict') == 'alarm'
            continue
        if item.get('context'):
            if item.get('thermal_rechecked') and item.get('context_alert'):
                if item.get('scan_gap'):
                    update = item['scan_gap']['reason'] + '，请补充其他观测'
                    if update not in updates:
                        updates.append(update)
            elif item.get('thermal_update'):
                update = '同一像元复测' + item['context']['text'].replace('像元质量存疑', '结果存疑')
                if update not in updates:
                    updates.append(update)
            elif item.get('thermal_late') and item.get('context_alert'):
                late_heat=True
                fixed_review |= item['context'].get('fixed_review',False)
            elif item.get('thermal_followup') and item.get('context_alert'):
                current_followup=True
                fixed_review |= item['context'].get('fixed_review',False)
            elif item.get('context_alert') and item['context'].get('fixed_review'):
                fixed_review=True
            elif item.get('context_alert'):
                satellite=True
                if item.get('persistent'):
                    votes['satellite'] = '卫星热异常'
            elif 'exposure' in item:
                # Only relate() supplies exposure within the incident window.
                # Independent stations can report different hazards at once.
                weather |= item['exposure']
                visibility_limited |= item.get('low_visibility',False)
            continue
        if item['verdict']!='alarm':
            continue
        source=item['source']
        if source=='camera' and item.get('coverage')!='inside':
            weak=True
        elif source in _NAMES:
            votes.setdefault(source, _NAMES[source])
    if limited:
        reasons.append('部分画面无法判明，请补充其他机位或现场核查')
    if missing:
        reasons.append('有报警机位未收到现场画面，请调看其他机位')
    if changed:
        reasons.append('原监测背景无法确认，请调看其他机位')
    elif weak:
        reasons.append('报警机位视野待核实')
    if satellite:
        reasons.append('现场位于热异常像元范围内，需核对热源')
    if current_followup:
        reasons.append('核查期间卫星发现热异常，请核对现场热源')
    if late_heat:
        reasons.append('卫星热异常在接警满 15 分钟后才收到，请对照现场反馈复核')
    reasons.extend(updates)
    if fixed_review:
        reasons.append('固定热源附近出现额外升温，请核查周边是否有新火点')
    highlights = list(reasons)
    if weather:
        reasons.append('同期有低湿或较强风记录')
    if visibility_limited:
        reasons.append('同期有低能见度记录，请核对烟感或热红外观测')
        highlights.append(reasons[-1])
    if flight and flight.get('superseded'):
        reasons.append('无人机授权配置已变化，请重新核查')
        highlights.append(reasons[-1])
    elif flight:
        advisory=flight['verdict']=='alarm' or bool(flight.get('prior_alarm'))
        if flight['aligned'] and flight['verdict']=='alarm' and flight.get('period')=='intake':
            votes['aircraft'] = '无人机'
        label={'alarm':'发现异常','clear':'未见异常，仍需地面核实','unknown':'画面无法判明'}[flight['verdict']]
        if flight.get('prior_alarm'):
            landing = '未见异常' if flight['verdict']=='clear' else '无法判明'
            report = '无人机飞行中曾报告异常，降落时回报' + landing
        else:
            report = '无人机回报' + label
        if not flight['aligned']:
            report += '，航线与当前位置尚未核对'
        if flight.get('period')=='followup':
            report += '，收到回报时距接警已满 15 分钟'
        elif flight.get('period')!='intake':
            report += '，回报时间待核对'
        reasons.append(report)
        if flight.get('prior_alarm') or not flight['aligned'] or flight.get('period')!='intake':
            highlights.append(report)
    field=next((r['findings']['field'] for r in reversed(records) if r.get('findings',{}).get('field')),None)
    if field:
        reasons.append('现场反馈'+{'alarm':'发现异常','clear':'未见异常','unknown':'暂无法判断'}[field])
    manual = {k for r in records for k in r.get('findings',{}) if k in _NAMES}
    if not (readings or flight or field or manual or renewed):
        return None
    conflict=disagreement(readings,records,flight,renewed)
    if conflict and field=='clear':
        title='现场反馈与异常线索不一致，请复核'
    elif field=='alarm':
        title='现场报告异常，请核对应急处置'
    elif conflict and field=='unknown' and any(
            r.get('findings',{}).get('field')=='clear' for r in records):
        title='现场暂无法判明，请复核先前的分歧'
    elif conflict:
        title='观测结果有分歧，请核对各处记录'
    elif not has_location:
        title='请确认位置，再核对各路观测范围'
    elif len(votes)>=2:
        title='多类观测提示异常，请优先核查'
    elif current_followup:
        title='核查期间出现新的热源线索，请复核'
    elif late_heat:
        title='收到延迟的卫星热异常记录，请复核'
    elif updates:
        title='先前的热源线索仍需核查'
    elif satellite or fixed_review or advisory or votes or weak or any(
            r.get('findings',{}).get(k)=='alarm' for r in records for k in manual):
        title='异常线索待核实，请补充独立观测'
    else:
        title='现有观测不足以排除火情'
    return dict(title=title, sources=sorted(votes.values()), reasons=reasons, conflict=conflict,
                highlights=highlights)

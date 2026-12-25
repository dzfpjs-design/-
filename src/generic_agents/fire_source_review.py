"""Operator drill-down for an already authorized incident. Never adds a sensor vote."""
from collections import defaultdict

_NAMES = {'camera':'摄像头','sensor':'烟感','satellite':'卫星','weather':'气象',
          'aircraft':'无人机','field':'现场'}
_READINGS = {'alarm':'发现异常','clear':'未见异常','unknown':'无法判明'}
_GUIDE = {
    'camera':'对照报警前后画面，核对烟羽位置和机位视野。',
    'sensor':'核对烟感位置、读数和采集时间。',
    'satellite':'核对观测时间和像元范围，并与地面观测比对。',
    'weather':'气象用于判断观测条件和火险，不参与火情确认。',
    'aircraft':'核对航线、回报时间和现场反馈。',
    'field':'核对到场位置和时间，再与异常线索逐项比较。',
}


def _channel(r):
    kind = (r.get('context') or {}).get('kind')
    if kind=='weather' or r.get('metric')=='fire_weather':
        return 'weather'
    if kind in ('thermal','gap') or r.get('metric')=='thermal_anomaly':
        return 'satellite'
    return r.get('source')


def _view(source, rows, votes):
    if source=='weather':
        valid = [r for r in rows if 'exposure' in r]
        if any(r.get('low_visibility') for r in valid):
            return '能见度低','context','能见度较低，请结合烟感和热红外核对。'
        if any(r['exposure'] for r in valid):
            return '低湿或风大','context',None
        return ('同期参考' if valid else '缺同期记录'),'context',None
    if source=='satellite':
        if any(r.get('thermal_late') and not r.get('thermal_rechecked') for r in rows):
            return '延后收到','check','比对观测和接收时间，确认现场人员是否已核查这处热源。'
        if '卫星热异常' in votes:
            return '持续热异常','support',None
        if '遥感观测' in votes:
            return '发现异常','support',None
        if any(r.get('thermal_followup') and not r.get('thermal_rechecked') for r in rows):
            return '后续升温','check','核查期间出现新线索，请比对最近的地面反馈。'
        if any(r.get('context_alert') and not r.get('thermal_rechecked') for r in rows):
            return '热源待核','check',None
        if any(r.get('scan_gap') for r in rows):
            return '复测中断','check','请补充其他观测，先前的热源仍需核实。'
        if any(r.get('thermal_rechecked') for r in rows):
            return '已有复测','check','对照前后两次观测，先前的热源仍需核实。'
        if any(r.get('context_scope')=='inside' and (r.get('context') or {}).get('kind')=='thermal'
               for r in rows):
            return '未见热异常','context','未发现热异常仍需核对地面情况。'
        if any((r.get('context') or {}).get('kind')=='gap' for r in rows):
            return '观测受限','check','请补充可用的卫星观测或核查地面情况。'
        if all(r.get('context_scope') in ('other_cell','outside') for r in rows):
            return '未覆盖','check','请核对事件位置和对应像元。'
        if any(r.get('context_scope')=='unlocated' for r in rows):
            return '位置待核','check','请先确认事件位置。'
        if all(r.get('context_scope')=='earlier' for r in rows):
            return '仅供回顾','context',None
    if source=='camera':
        if '摄像头' in votes:
            return '视野内报警','support',None
        if all(r.get('review_only') for r in rows):
            return '仅供回顾','context',None
        if any(r.get('signal_missing') for r in rows):
            return '缺少画面','check','请调看其他机位或核查现场。'
        if any(r.get('view_changed') or r.get('view_unverified') or r.get('picture_issue') for r in rows):
            return '视野待核','check','核对镜头方向和画面清晰度，必要时调看其他机位。'
        if all(r.get('coverage') in ('outside','blocked') for r in rows):
            return '未覆盖','check','当前机位未覆盖现场，请调看其他机位。'
        if any(r.get('verdict')=='alarm' for r in rows):
            return '范围待核','check',None
    if source=='sensor' and '烟雾传感器' in votes:
        return '读数异常','support',None
    if any(r.get('verdict')=='clear' for r in rows):
        return '未见异常','context',None
    return '待核实','check',None


def _flight(flight, votes):
    if flight.get('superseded'):
        return '授权已变化','check','请核对当前授权并重新取得观测。'
    if not flight['aligned']:
        return '航线待核','check','航线与当前事件位置尚未核对。'
    if flight.get('prior_alarm'):
        return '飞行中曾报警','check','飞行中与降落时的回报不同，请分开核对。'
    if flight.get('period') not in ('intake','followup'):
        return '时间待核','check',None
    if '无人机' in votes:
        return '回报异常','support',None
    if flight['verdict']=='alarm':
        return '后续异常','check','接警满 15 分钟后收到异常回报，请重新核查现场。'
    if flight['verdict']=='clear':
        return '回报未见异常','check','请核实观测是否覆盖异常位置，并到场核查。'
    return _READINGS[flight['verdict']],'context',None


def channels(readings, records, flight, votes):
    """Indices address the current response only. Never expose database or device IDs."""
    groups, reports, latest = defaultdict(list), defaultdict(list), {}
    for index,r in enumerate(readings):
        groups[_channel(r)].append(index)
    for row in records:
        for source,verdict in (row.get('findings') or {}).items():
            if source in ('camera','satellite','sensor','field') and verdict in _READINGS:
                label = '现场反馈' if source=='field' else '人工补报'
                latest[source] = _READINGS[verdict]
                reports[source].append(dict(text=label+' · '+_READINGS[verdict],at=row.get('completed_at')))
    result = []
    for source,name in _NAMES.items():
        indices = groups[source]
        notes = reports[source]
        if source=='aircraft' and flight:
            label,tone,guide = _flight(flight,votes)
            if not flight.get('superseded'):
                if flight.get('prior_alarm'):
                    notes.append(dict(text='飞行中回报异常', at=flight.get('prior_at')))
                kind = '降落回报' if flight.get('prior_alarm') else '无人机回报'
                notes.append(dict(text=kind+' · '+_READINGS[flight['verdict']],at=flight.get('at')))
        elif indices:
            label,tone,guide = _view(source,[readings[i] for i in indices],votes)
        elif notes:
            label = latest[source] if source=='field' else '人工补报'
            tone,guide = 'reported',None
        else:
            continue
        result.append(dict(name=name,label=label,tone=tone,guide=guide or _GUIDE[source],
                           items=indices,reports=notes))
    return result

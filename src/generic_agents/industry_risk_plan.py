"""Prioritize patrols from forecast inputs. No fire probabilities or public warnings."""
from datetime import datetime, timedelta
from heapq import heappop, heappush
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from pydantic import Field, StrictBool, StringConstraints

from .contracts import Contract

CHINA = ZoneInfo("Asia/Shanghai")
Name = Annotated[str, StringConstraints(max_length=40, strip_whitespace=True,
                                        pattern=r'^[^\x00-\x1f<>]*$')]
ForecastTime = Annotated[str, StringConstraints(max_length=16)]
Flag = Literal['yes', 'no', 'unknown']


class Zone(Contract):
    name: Name = ''
    vegetation: Flag = 'unknown'
    exposed: Flag = 'unknown'
    history: Flag = 'unknown'
    camera: Name = ''


class Conditions(Contract):
    humidity: float | None = Field(default=None, ge=0, le=100, strict=True, allow_inf_nan=False)
    wind: float | None = Field(default=None, ge=0, le=150, strict=True, allow_inf_nan=False)
    rain: float | None = Field(default=None, ge=0, le=3000, strict=True, allow_inf_nan=False)
    warning: Flag = 'unknown'


class Window(Contract):
    start: ForecastTime = ''
    end: ForecastTime = ''
    forecasts: list[Conditions] = Field(min_length=1, max_length=8)


class Road(Contract):
    a: Name = ''
    b: Name = ''
    minutes: int | None = Field(default=None, strict=True, ge=1, le=1440)
    blocked: StrictBool = False


class Plan(Contract):
    source: Annotated[str, StringConstraints(strip_whitespace=True, max_length=100,
                                            pattern=r'^[^\x00-\x1f<>]*$')] = ''
    issued: ForecastTime = ''
    season: Flag = 'unknown'
    origin: Name = ''
    dwell: int = Field(default=10, strict=True, ge=1, le=180)
    zones: list[Zone] = Field(min_length=1, max_length=8)
    windows: list[Window] = Field(min_length=1, max_length=6)
    roads: list[Road] = Field(max_length=48)


def local_time(value):
    try:
        date = datetime.strptime(value, '%Y-%m-%dT%H:%M')
    except ValueError:
        raise HTTPException(422, '请填写完整的发布时间和巡护起止时间。') from None
    if date.isoformat(timespec='minutes') != value:
        raise HTTPException(422, '请核对时间格式。')
    return date.replace(tzinfo=CHINA)


def _priority(zone, weather, season, signals):
    # Transparent planning weights, not a calibrated danger index. A warning
    # outranks combinations of lower-weight factors even when other data is absent.
    reasons, missing = [], []
    score = 0
    for value, label, text, points in [
        (weather.warning, '预警', '已有高火险预警', 12),
        (zone.vegetation, '植被', '植被偏干', 2),
        (zone.exposed, '地形', '山脊或风口', 1),
        (zone.history, '历史火情', '有历史火情', 1),
        (season, '防火期', '高火险期', 1),
    ]:
        if value == 'yes':
            score += points
            reasons.append(text)
        if value == 'unknown':
            missing.append(label)
    for val, label, text, points in [
        (weather.humidity, '湿度', '湿度偏低', 2 if (weather.humidity or 0) <= 35 else 0),
        (weather.wind, '风速', '风速偏大', 2 if (weather.wind or 0) >= 8 else 0),
        (weather.rain, '降水', '少雨', 1 if (weather.rain or 0) < 1 else 0),
    ]:
        if val is None:
            missing.append(label)
        elif points:
            reasons.append(text)
            score += points
    for note in signals.get(zone.name, []):
        score += 3
        reasons.append(note)
    if score >= 5:
        level, frequency = '优先巡护', '建议加密巡护'
    elif missing:
        level, frequency = '资料待补', '先核实缺项'
    elif score >= 2:
        level, frequency = '加强关注', '建议增加一轮'
    else:
        level, frequency = '常规关注', '保持日常频次'
    return dict(name=zone.name, score=score, warning=weather.warning == 'yes',
                level=level, frequency=frequency, missing=missing, reasons=reasons,
                camera=zone.camera)


def _paths(plan):
    roads, seen = {}, set()
    for road in plan.roads:
        if not road.a or not road.b or road.a == road.b or (not road.blocked and not road.minutes):
            raise HTTPException(422, '请核对每段道路的起点、终点和通行时间。')
        edge = frozenset([road.a, road.b])
        if edge in seen:
            raise HTTPException(422, '同一段双向道路请只登记一次。')
        seen.add(edge)
        if not road.blocked:
            roads.setdefault(road.a, []).append((road.minutes, road.b))
            roads.setdefault(road.b, []).append((road.minutes, road.a))
    paths = {}
    for start in [plan.origin, *(zone.name for zone in plan.zones)]:
        pending, found = [(0, [start])], {}
        while pending:
            cost, path = heappop(pending)
            here = path[-1]
            if here in found:
                continue
            found[here] = cost, path
            for minutes, there in roads.get(here, []):
                if there not in found:
                    heappush(pending, (cost + minutes, path+[there]))
        paths[start] = found
    return paths


def _tour(plan, paths, places, minutes):
    # Exact shortest round trip for each subset, with time at every inspected
    # point. Transit through an unselected zone does not count as a patrol.
    jobs = [p['name'] for p in places]
    best = {(0,plan.origin):(0, [])}
    rank, stops = (), []
    for mask in range(1<<len(jobs)):
        for last in [plan.origin, *jobs]:
            if (mask,last) not in best:
                continue
            cost, visit = best[mask,last]
            duration = cost + paths[last][plan.origin][0]
            selected = [p for p in places if p['name'] in visit]
            value = (sum(p['warning'] for p in selected),
                     sum(p['level']=='优先巡护' for p in selected),
                     sum(p['score']+1+int(bool(p['missing'])) for p in selected), -duration)
            if value > rank:
                rank, stops = value, visit
            for i, dest in enumerate(jobs):
                if mask & (1<<i) or dest not in paths[last]:
                    continue
                arrival = cost + paths[last][dest][0] + plan.dwell
                if arrival + paths[dest][plan.origin][0] > minutes:
                    continue
                key = (mask | (1<<i),dest)
                if key not in best or best[key][0]>arrival:
                    best[key] = arrival, visit+[dest]
    route = [plan.origin]
    for dest in stops+[plan.origin]:
        route.extend(paths[route[-1]][dest][1][1:])
    for p in places:
        if p['name'] not in stops:
            p['omitted'] = '无可通道路' if p['name'] not in paths[plan.origin] else '时段内无法兼顾'
    return dict(path=route if stops else [], stops=stops, minutes=-rank[-1])


def forecast(plan, clock, signals=None):
    if not plan.source or not plan.origin:
        raise HTTPException(422, '请填写气象预报来源和巡护出发点。')
    issued = local_time(plan.issued)
    if issued > clock:
        raise HTTPException(422, '预报发布时间不能晚于当前时间。')
    names = {z.name for z in plan.zones}
    if '' in names or len(names)!=len(plan.zones) or plan.origin in names:
        raise HTTPException(422, '出发点与各巡护点应分别命名，请检查空白或重名。')
    paths = _paths(plan)
    results = []
    previous = None
    for window in plan.windows:
        start, end = local_time(window.start), local_time(window.end)
        if previous and start<previous:
            raise HTTPException(422, '各时段请按先后排列，避免重叠。')
        if end<=start or end-start>timedelta(days=1) or end<=clock or start<issued:
            raise HTTPException(422, '巡护时段应在预报发布后，尚未结束且不超过一天。')
        previous = end
        if len(window.forecasts)!=len(plan.zones):
            raise HTTPException(422, '请逐区核对气象预报。')
        places = [_priority(z, f, plan.season, signals or {}) for z,f in zip(plan.zones,window.forecasts,strict=True)]
        places.sort(key=lambda p:(-p['score'],p['name']))
        minutes = int((end-max(start,clock)).total_seconds()//60)
        route = _tour(plan, paths, places, minutes)
        results.append(dict(start=window.start, end=window.end, places=places, **route))
    return results

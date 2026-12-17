"""Plan only over operator-approved directed segments. Never synthesize waypoints.

A leg identifies a pre-cleared trajectory at the controller, not a straight line
between its endpoints. Distances, conservative flight times (including takeoff
and landing), observation coverage and time budgets come from the operator.
"""
from heapq import heappop, heappush
from math import asin, cos, radians, sin, sqrt
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, StrictBool, model_validator

from .contracts import Contract, digest


class Stop(Contract):
    name: str = Field(pattern=r'^[\u4e00-\u9fa5A-Za-z0-9_-]{1,36}$')
    longitude: float = Field(strict=True, ge=-180, le=180, allow_inf_nan=False)
    latitude: float = Field(strict=True, ge=-90, le=90, allow_inf_nan=False)
    coverage_m: float = Field(default=0, strict=True, ge=0, allow_inf_nan=False)


class Leg(Contract):
    code: str = Field(pattern=r'^[A-Za-z0-9_-]{1,64}$')
    origin: str
    destination: str
    seconds: int = Field(strict=True, gt=0, le=2147483647)
    distance_m: int = Field(strict=True, gt=0, le=2147483647)


class Corridor(Contract):
    approval: str = Field(pattern=r'^[A-Za-z0-9_-]{1,96}$')
    valid_until: AwareDatetime
    home: str
    stops: list[Stop] = Field(min_length=2, max_length=256)
    legs: list[Leg] = Field(min_length=2, max_length=768)

    @model_validator(mode='after')
    def validate_network(self):
        names = {s.name for s in self.stops}
        if (self.home not in names or len(names) != len(self.stops)
                or len({leg.code for leg in self.legs}) != len(self.legs)
                or any(leg.origin == leg.destination or {leg.origin, leg.destination} - names
                       for leg in self.legs)):
            raise ValueError('请核对机场、航点和航段。')
        return self


class Conditions(Contract):
    authorization_revision: int = Field(strict=True, ge=1)
    device_id: str = Field(pattern=r'^[A-Za-z0-9_-]{1,64}$')
    approval: str = Field(pattern=r'^[A-Za-z0-9_-]{1,96}$')
    measured_at: AwareDatetime
    state: Literal['ready', 'grounded', 'low_battery', 'link_lost', 'airborne']
    battery_pct: int = Field(strict=True, ge=0, le=100)
    remaining_seconds: int = Field(strict=True, ge=0, le=2147483647)
    reserve_seconds: int = Field(strict=True, gt=0, le=2147483647)
    observation_seconds: int = Field(strict=True, gt=0, le=2147483647)
    weather_clear: StrictBool
    airspace_clear: StrictBool
    blocked_legs: list[str] = Field(max_length=768)
    return_authorized: StrictBool = False
    request_id: UUID | None = None


def _offset(stop, point):
    dlat, dlon = radians(stop.latitude - point['lat']), radians(stop.longitude - point['lon'])
    part = sin(dlat/2)**2 + cos(radians(stop.latitude))*cos(radians(point['lat']))*sin(dlon/2)**2
    return 12_742_000 * asin(sqrt(min(1, part)))


def _paths(network, blocked, reverse=False):
    graph = {s.name: [] for s in network.stops}
    for leg in network.legs:
        if leg.code not in blocked:
            a, b = leg.origin, leg.destination
            graph[b if reverse else a].append((a if reverse else b, leg))
    best, queue = {}, [(0, (), network.home)]
    while queue:
        seconds, path, name = heappop(queue)
        if name in best:
            continue
        best[name] = seconds, path
        for dest, leg in graph[name]:
            if dest not in best:
                route = (leg.code, *path) if reverse else (*path, leg.code)
                heappush(queue, (seconds + leg.seconds, route, dest))
    return best


def unavailable(c):
    if not c or c.state == 'link_lost':
        return '设备失联，等待恢复连接。' if c else '未收到最新飞行条件。'
    if c.state == 'low_battery' or not c.battery_pct:
        return '电量不足，暂不能起飞。'
    if c.state != 'ready':
        return '设备暂不能起飞。'
    if not c.airspace_clear:
        return '空域条件未通过。'
    if not c.weather_clear:
        return '气象条件未通过。'
    return ''


def evaluate(network, c, point, when):
    """Return a public itinerary and a private flight manifest, or a specific refusal."""
    if reason := unavailable(c):
        return {'reason': reason}
    if not point:
        return {'reason': '请先确认事件位置。'}
    if c.approval != network.approval or when >= network.valid_until:
        return {'reason': '航线授权已失效。'}
    nearby = [(s.name, _offset(s, point)) for s in network.stops
              if s.name != network.home and s.coverage_m and _offset(s, point) <= s.coverage_m]
    if not nearby:
        return {'reason': '已核准的观测点无法覆盖现场。'}
    blocked = set(c.blocked_legs)
    out, back = _paths(network, blocked), _paths(network, blocked, reverse=True)
    feasible = [(out[name][0] + back[name][0], offset, name) for name, offset in nearby
                if name in out and name in back]
    if not feasible:
        return {'reason': '暂无可用的往返航线。'}
    travel, offset, name = min(feasible)
    total = travel + c.observation_seconds
    margin = c.remaining_seconds - c.reserve_seconds - total
    if margin < 0:
        return {'reason': f'往返和观察需 {total} 秒，扣除预留电量后还差 {-margin} 秒。'}
    if (network.valid_until - when).total_seconds() <= total:
        return {'reason': '航线授权剩余时间不足以完成往返。'}
    outbound, inbound = list(out[name][1]), list(back[name][1])
    by_code = {leg.code: leg for leg in network.legs}
    distance = sum(by_code[k].distance_m for k in outbound + inbound)
    plan = dict(distance_m=distance, duration_seconds=total, observation_seconds=c.observation_seconds)
    manifest = dict(approval=network.approval, outbound=outbound, inbound=inbound, plan=plan)
    view = dict(outbound=[network.home, *[by_code[k].destination for k in outbound]],
                inbound=[name, *[by_code[k].destination for k in inbound]], offset_m=round(offset),
                **plan, margin_seconds=margin, reserve_seconds=c.reserve_seconds)
    return dict(view=view, manifest=manifest, route_digest=digest([point, manifest]))

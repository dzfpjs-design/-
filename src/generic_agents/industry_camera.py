"""Horizontal field-of-view check for a fixed camera assigned to one monitored object."""
from math import atan2, cos, degrees, radians, sin, sqrt
from typing import Literal

from pydantic import Field

from .contracts import Contract


class CameraView(Contract):
    longitude: float = Field(strict=True, ge=-180, le=180, allow_inf_nan=False)
    latitude: float = Field(strict=True, ge=-90, le=90, allow_inf_nan=False)
    heading: float = Field(strict=True, ge=0, lt=360, allow_inf_nan=False)
    hfov: float = Field(strict=True, gt=0, le=360, allow_inf_nan=False)
    range_m: float = Field(strict=True, gt=0, le=100000, allow_inf_nan=False)
    obstruction: Literal['unknown', 'clear', 'blocked'] = 'unknown'


def task_point(db, p, row):
    """Only a confirmed point for this workspace, application and incident qualifies."""
    from .industry_desk import _records
    point = db.scalar(_records(p, row, 'place').limit(1))
    if point:
        return {k: point.data['value'][k] for k in ('lon', 'lat', 'revision')}
    return None


def coverage(view, point):
    """Estimate horizontal coverage, never infer terrain clearance from a bearing."""
    if not view:
        return 'unknown', '未登记机位视野'
    if view['obstruction'] == 'blocked':
        return 'blocked', '监测方向已登记有遮挡'
    if not point:
        return 'unknown', '事件位置尚未确认'
    distance, offset = _geometry(view, point)
    if distance > view['range_m']:
        return 'outside', f"距事件约 {distance:.0f} 米，超出有效范围 {view['range_m']:g} 米"
    if distance < 1 or abs(view['latitude']) == 90:
        return 'unknown', '无法确定机位到事件的方向'
    half = view['hfov'] / 2
    arc = f'距事件约 {distance:.0f} 米，偏离朝向 {offset:.1f}°'
    if offset > half:
        return 'outside', f'{arc}，超出半视角 {half:g}°'
    if view['obstruction'] != 'clear':
        return 'unknown', f'{arc}，方向在视野内，遮挡待核实'
    return 'inside', f'{arc}，在半视角 {half:g}° 内，登记无遮挡'


def _geometry(view, point):
    lat, target = radians(view['latitude']), radians(point['lat'])
    delta = radians(point['lon'] - view['longitude'])
    a = sin((target - lat) / 2)**2 + cos(lat) * cos(target) * sin(delta / 2)**2
    distance = 2 * 6371008.8 * atan2(sqrt(a), sqrt(max(0, 1 - a)))
    bearing = degrees(atan2(sin(delta) * cos(target),
                            cos(lat) * sin(target) - sin(lat) * cos(target) * cos(delta)))
    return distance, abs((bearing - view['heading'] + 180) % 360 - 180)


def footprint_overlaps(view, point, radius):
    """Can the satellite uncertainty disk intersect the viewing sector? No terrain inference."""
    if not view or view['obstruction'] == 'blocked' or abs(view['latitude']) == 90:
        return False
    distance, offset = _geometry(view, point)
    if distance > view['range_m'] + radius:
        return False
    # Local distance to the nearest point of the finite sector, including its corners.
    angle = radians(max(0, offset - view['hfov'] / 2))
    along = distance * cos(angle)
    closest = min(view['range_m'], max(0, along))
    return (along - closest)**2 + (distance * sin(angle))**2 <= radius**2

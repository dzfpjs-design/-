"""Local screening of co-registered Himawari AHI B07/B13 observations.

This yields investigation cues, never a fire diagnosis or clearance. The day,
glint, background and temperature cutoffs are project heuristics. See
docs/FIRE_THERMAL.md for the input contract, assumptions and limitations.
"""
from calendar import isleap
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from math import acos, asin, ceil, cos, degrees, hypot, isfinite, pi, radians, sin, sqrt
from statistics import median

Pixel = tuple[int, int]
Temperatures = tuple[float, float]
Grid = Mapping[Pixel, Temperatures | None]
_COLD_SCREEN = 235.0
_WINDOW_RADII = (2, 3, 5, 7, 10)
_MAX_BAND_SKEW = 60
_CADENCE = 600
_TOLERANCE = 60


@dataclass(frozen=True, slots=True)
class ThermalSample:
    """A single pixel and its local native-grid neighbourhood, in kelvin.

    The grid keys are absolute column/line (same projection and scan). The
    centre pixel comes from this grid too. Exclude known water and masked
    background pixels in the adapter. An unavailable pixel has value None.
    """
    satellite: str
    pixel: Pixel
    observed_at: datetime
    observed13_at: datetime | None
    latitude: float
    longitude: float
    uncertainty_m: float
    grid: Grid
    satellite_longitude: float = 140.7
    cloud_masked: bool = False
    water_masked: bool = False


@dataclass(frozen=True, slots=True)
class FixedHeatSource:
    latitude: float
    longitude: float
    radius_m: float


def _number(x, lo, hi):
    return type(x) in (int, float) and lo <= x <= hi and isfinite(x)


def _location(latitude, longitude, radius):
    if not (_number(latitude, -90, 90) and _number(longitude, -180, 180)
            and _number(radius, 0, 1_000_000)):
        raise ValueError('Invalid location or radius')


def distance_m(lat1, lon1, lat2, lon2):
    a = sin(radians(lat2-lat1)/2)**2 + cos(radians(lat1))*cos(radians(lat2))*sin(radians(lon2-lon1)/2)**2
    return 12_742_000 * asin(sqrt(min(1, a)))


def _utc(stamp):
    if not isinstance(stamp, datetime) or stamp.utcoffset() is None:
        raise ValueError('A timezone-aware scan time is required')
    return stamp.astimezone(timezone.utc)


def _illumination(sample, stamp):
    # NOAA fractional-year approximation, evaluated in UTC at the scan line.
    hour = stamp.hour + stamp.minute/60 + stamp.second/3600
    year = 366 if isleap(stamp.year) else 365
    g = (2*pi/year) * (stamp.timetuple().tm_yday - 1 + (hour-12)/24)
    eq = 229.18 * (.000075 + .001868*cos(g) - .032077*sin(g) -
                   .014615*cos(2*g) - .040849*sin(2*g))
    dec = (.006918 - .399912*cos(g) + .070257*sin(g) - .006758*cos(2*g)
           + .000907*sin(2*g) - .002697*cos(3*g) + .00148*sin(3*g))
    ha = radians(hour*15 + eq/4 + sample.longitude - 180)
    lat = radians(sample.latitude)
    east = -cos(dec)*sin(ha)
    north = cos(lat)*sin(dec) - sin(lat)*cos(dec)*cos(ha)
    up = sin(lat)*sin(dec) + cos(lat)*cos(dec)*cos(ha)
    zenith = degrees(acos(min(1., max(-1., up))))
    light = 'day' if zenith <= 80 else 'night' if zenith >= 96 else 'twilight'
    # Angle between the reflected solar vector and the view from a spherical
    # Earth to a nominal geostationary satellite. A caution flag only.
    dl = radians(sample.satellite_longitude - sample.longitude)
    x, y, z = sin(dl), -sin(lat)*cos(dl), cos(lat)*cos(dl)-6371/42164
    if z <= 0:
        raise ValueError('Pixel outside geostationary view')
    cosine = (-east*x - north*y + up*z) / hypot(x, y, z)
    glint = degrees(acos(min(1., max(-1., cosine))))
    return light, round(zenith, 2), round(glint, 2), max(0., up)


def _valid(pair):
    return (isinstance(pair, tuple) and len(pair) == 2
            and _number(pair[0], 120, 500) and _number(pair[1], 120, 400))


def _robust(values):
    mid = median(values)
    spread = 1.4826 * median(abs(v-mid) for v in values)
    return mid, spread


def _background(sample, hot_limit):
    cx, cy = sample.pixel
    previous = 1
    thermal, difference = [], []
    for radius in _WINDOW_RADII:
        for x in range(cx-radius, cx+radius+1):
            for y in range(cy-radius, cy+radius+1):
                if max(abs(x-cx), abs(y-cy)) <= previous:
                    continue
                value = sample.grid.get((x, y))
                if not _valid(value):
                    continue
                sw, lw = value
                if min(sw, lw) <= _COLD_SCREEN or sw >= hot_limit:
                    continue
                thermal.append(sw)
                difference.append(sw-lw)
        area = (2*radius+1)**2 - 9
        if len(thermal) >= max(12, ceil(.2*area)):
            return radius, len(thermal), _robust(thermal), _robust(difference)
        previous = radius
    return None


def _score(s, stamp, fixed):
    light, zenith, glint, sun = _illumination(s, stamp)
    result = dict(source='satellite', satellite=s.satellite, observed_at=stamp.isoformat(),
                  latitude=s.latitude, longitude=s.longitude, uncertainty_m=ceil(s.uncertainty_m),
                  daylight=light, solar_zenith_deg=zenith, glint_deg=glint, bt07_k=None, bt13_k=None,
                  delta_k=None, anomaly=None, absolute_candidate=False, needs_observation=True)

    def flag(quality, reason):
        return {**result, 'quality': quality, 'reason': reason}

    pair = s.grid.get(s.pixel)
    if not _valid(pair) or s.observed13_at is None:
        return flag('missing', '波段资料不全，请补充观测。')
    if abs((_utc(s.observed13_at)-stamp).total_seconds()) > _MAX_BAND_SKEW:
        return flag('missing', '双波段采集时间不一致，请重新选取同次观测。')
    sw, lw = pair
    delta = sw-lw
    absolute = sw >= 320 and delta >= 20
    result.update(bt07_k=round(sw, 3), bt13_k=round(lw, 3), delta_k=round(delta, 3),
                  absolute_candidate=absolute)
    if s.cloud_masked or lw <= _COLD_SCREEN:
        return flag('possibly_obscured', '疑有云层遮挡，请调看其他观测。')
    if s.water_masked:
        return flag('suspect', '像元位于水面，请核对岸线和反射干扰。')
    if light == 'twilight':
        return flag('twilight', '晨昏交界，需结合前后时次核实。')
    if light == 'day' and glint <= 15:
        return flag('suspect', '可能受太阳反射影响，请调看其他观测。')
    if any(distance_m(s.latitude, s.longitude, f.latitude, f.longitude) <=
           result['uncertainty_m'] + f.radius_m for f in fixed):
        return flag('fixed_source', '覆盖范围与登记热源重叠，请核对周边是否另有异常。')

    sw_min, delta_min = 310 + 25*sun, 10 + 10*sun
    background = _background(s, sw_min)
    if not background:
        return flag('insufficient_background', '可用背景像元不足，请结合其他视角复核。')
    radius, count, (mid, spread), (gap, gap_spread) = background
    result.update(background_radius_px=radius, background_count=count, background07_k=round(mid, 3),
                  background_delta_k=round(gap, 3), excess07_k=round(sw-mid, 3),
                  excess_delta_k=round(delta-gap, 3))
    hot = sw >= sw_min and delta >= delta_min
    if hot and sw-mid >= max(8., 3.5*spread) and delta-gap >= max(6., 3.5*gap_spread):
        result['anomaly'] = True
        return flag('usable', '双波段与周边背景相比出现热异常，需核对现场。')
    if hot or absolute:
        return flag('suspect', '绝对温度与背景判读尚不一致，请复核。')
    result.update(anomaly=False, needs_observation=False)
    return flag('usable', '本次未检出明显热异常。')


def assess_series(samples: Iterable[ThermalSample], *,
                  fixed_sources: Iterable[FixedHeatSource] = ()) -> list[dict]:
    """Chronological samples of one AHI full-disk pixel. Do not merge histories."""
    fixed = tuple(fixed_sources)
    for f in fixed:
        _location(f.latitude, f.longitude, f.radius_m)
    track, previous, count, records = None, None, 0, []
    for s in samples:
        _location(s.latitude, s.longitude, s.uncertainty_m)
        if (not s.uncertainty_m or s.satellite not in ('Himawari-8', 'Himawari-9')
                or not _number(s.satellite_longitude, -180, 180)
                or not isinstance(s.pixel, tuple) or len(s.pixel) != 2
                or not all(type(x) is int and 1 <= x <= 5500 for x in s.pixel)
                or type(s.cloud_masked) is not bool or type(s.water_masked) is not bool):
            raise ValueError('Invalid AHI geometry or mask')
        key = s.satellite, s.pixel, s.latitude, s.longitude, s.satellite_longitude
        if track and key != track:
            raise ValueError('Different grids, pixels or locations in the same history')
        stamp = _utc(s.observed_at)
        if previous:
            elapsed = (stamp-previous).total_seconds()
            if elapsed <= 0:
                raise ValueError('Duplicate or out-of-order scan')
            if abs(elapsed-_CADENCE) > _TOLERANCE:
                count = 0
        row = _score(s, stamp, fixed)
        count = count+1 if row['anomaly'] is True else 0
        row.update(consecutive=count, persistent=count >= 3)
        if row['persistent']:
            row['reason'] = '同一像元连续出现热异常，请优先安排独立核查。'
        records.append(row)
        track, previous = key, stamp
    return records


def attributes(result: dict) -> dict:
    """Omit unavailable measurements. Missing anomaly must never become False."""
    return {key:value for key, value in result.items() if value is not None}

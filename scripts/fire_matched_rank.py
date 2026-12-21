"""Offline, truth-blind top-one AHI rankings for a fixed 11-by-11 search area.

The native 21-by-21 grid provides the same halo at every search position.
There is no detection threshold. Even a uniform scene gets a rank, and a
missing score means insufficient evidence, never a negative observation.
"""
from collections.abc import Iterable
from datetime import timedelta

from generic_agents.fire_thermal import (
    ThermalSample, _COLD_SCREEN, _MAX_BAND_SKEW, _TOLERANCE,
    _illumination, _robust, _utc, _valid,
)

_RING = tuple((dx, dy) for dy in range(-5, 6) for dx in range(-5, 6)
              if max(abs(dx), abs(dy)) >= 2)
_MIN_BACKGROUND = 23  # ceil(20% of the 112 cells outside the central 3x3)


def _baseline(values):
    center, spread = _robust(values)
    # Floor the scaled MAD in kelvin to avoid magnifying near-constant noise.
    return center, max(1., spread)


def _clock(sample):
    if sample.observed13_at is None:
        return None
    stamp = _utc(sample.observed_at)
    other = _utc(sample.observed13_at)
    if abs((stamp - other).total_seconds()) <= _MAX_BAND_SKEW:
        return stamp, other
    return None


def _history(current, clock, earlier):
    """One unambiguous observation per relative UTC day, independent of order."""
    light = _illumination(current, clock[0])[0]
    days = {}
    for sample in earlier:
        if (sample.satellite != current.satellite or sample.pixel != current.pixel
                or sample.satellite_longitude != current.satellite_longitude
                or sample.latitude != current.latitude or sample.longitude != current.longitude):
            continue
        past = _clock(sample)
        if not past:
            continue
        # Relative intervals also work for line times straddling UTC midnight.
        day = round((clock[0] - past[0]) / timedelta(days=1))
        if not 1 <= day <= 7 or any(
                abs((a - b - timedelta(days=day)).total_seconds()) > _TOLERANCE
                for a, b in zip(clock, past)):
            continue
        if _illumination(sample, past[0])[0] != light:
            continue
        if day in days and days[day] != sample:
            days[day] = None  # conflicting records cannot be chosen by temperature
        else:
            days[day] = sample
    return [s for s in days.values() if s is not None]


def _usable(sample):
    # ThermalSample flags describe the anchor. Any other known masked
    # background cells must already be None in the adapter's native grid.
    masked = sample.cloud_masked or sample.water_masked
    return {p: pair for p, pair in sample.grid.items()
            if not (masked and p == sample.pixel)
            and _valid(pair) and min(pair) > _COLD_SCREEN}


def _contrast(grid, pixel):
    """Return two local residuals in K and their respective spatial scales."""
    if pixel not in grid:
        return None
    x, y = pixel
    ring = [grid[x+dx, y+dy] for dx, dy in _RING if (x+dx, y+dy) in grid]
    if len(ring) < _MIN_BACKGROUND:
        return None
    # Relative cold-cloud proxy only. Two IR channels cannot certify clear sky.
    mid13, scale13 = _baseline([lw for sw, lw in ring])
    cold = mid13 - 3.5 * scale13
    sw, lw = grid[pixel]
    if lw < cold:
        return None
    ring = [(a, b) for a, b in ring if b >= cold]
    if len(ring) < _MIN_BACKGROUND:
        return None
    mid07, scale07 = _baseline([a for a, b in ring])
    gap, scale_gap = _baseline([a-b for a, b in ring])
    return sw-mid07, sw-lw-gap, scale07, scale_gap


def _offer(result, pixel, score):
    result['valid'] += 1
    if result['score'] is None or score > result['score']:
        result.update(pixel=list(pixel), score=float(score))


def rank(current: ThermalSample, earlier: Iterable[ThermalSample]) -> dict:
    """Independently maximize the weaker of B07 and B07−B13 standardized rises.

    Spatial compares with today's local background. Weekly compares today's
    local residuals with the same cell's residuals on 4–7 previous days,
    removing stable local excesses and scene-wide temperature shifts. Ties
    retain the first native (line, column) in scan order, without center bias.
    """
    result = {key: dict(pixel=None, score=None, valid=0) for key in ('spatial', 'weekly')}
    clock = _clock(current)
    if not clock:
        return result
    today = _usable(current)
    history = [_usable(s) for s in _history(current, clock, earlier)]
    cx, cy = current.pixel
    for y in range(cy-5, cy+6):
        for x in range(cx-5, cx+6):
            pixel = x, y
            local = _contrast(today, pixel)
            if local is None:
                continue
            heat, gap, scale_heat, scale_gap = local
            _offer(result['spatial'], pixel, min(heat / scale_heat, gap / scale_gap))
            if len(history) < 4:
                continue
            past = [v for grid in history if (v := _contrast(grid, pixel)) is not None]
            if len(past) < 4:
                continue
            fixed, variability = _baseline([v[0] for v in past])
            bias, noise = _baseline([v[1] for v in past])
            _offer(result['weekly'], pixel, min((heat-fixed) / variability, (gap-bias) / noise))
    return result

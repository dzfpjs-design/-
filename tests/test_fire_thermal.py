from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path

import pytest

from generic_agents.fire_thermal import FixedHeatSource, ThermalSample, assess_series, attributes
from scripts import fire_thermal_replay as replay

NIGHT = datetime(2019, 12, 30, 14, 10, tzinfo=timezone.utc)


def _frame(at=NIGHT, sw=320., lw=285., *, neighbours=(285., 282.)):
    grid = {(x, y): neighbours for x in range(90, 111) for y in range(90, 111)}
    grid[100, 100] = sw, lw
    return ThermalSample('Himawari-8', (100, 100), at, at+timedelta(seconds=1), -37.7, 149.6, 1910., grid)


def _single(frame, fixed=()):
    return assess_series([frame], fixed_sources=fixed)[0]


def test_dynamic_day_night_preserve_absolute_candidates_and_flat_result():
    night = _single(_frame())
    assert night['anomaly'] and night['daylight'] == 'night' and not night['persistent']
    assert night['background_radius_px'] == 2 and night['background_count'] == 16
    day = _single(_frame(NIGHT-timedelta(hours=12)))
    assert day['daylight'] == 'day' and day['quality'] == 'suspect'
    assert day['anomaly'] is None and day['absolute_candidate'] and day['needs_observation']
    stronger = _single(_frame(NIGHT-timedelta(hours=12), sw=368.))
    assert stronger['anomaly'] and stronger['quality'] == 'usable'
    assert _single(_frame(sw=292.))['anomaly'] is False
    clean = attributes(day)
    assert 'anomaly' not in clean and 'observed_at' in clean
    assert all(type(v) in (int, float, bool, str) for v in clean.values())
    assert json.loads(json.dumps(clean, allow_nan=False)) == clean


def test_twilight_reflections_and_cloud_masks_do_not_become_clear():
    equator = replace(_frame(datetime(2026, 3, 20, 2, 40, tzinfo=timezone.utc), 370., 292.),
                      latitude=0, longitude=140.7)
    assert _single(equator)['quality'] == 'suspect' and _single(equator)['glint_deg'] < 15
    for frame, quality in [
            (replace(_frame(), observed_at=NIGHT.replace(hour=9),
                     observed13_at=NIGHT.replace(hour=9)), 'twilight'),
            (_frame(sw=360., lw=210.), 'possibly_obscured'),
            (replace(_frame(), cloud_masked=True), 'possibly_obscured'),
            (replace(_frame(), water_masked=True), 'suspect'),
            (replace(_frame(), observed13_at=NIGHT+timedelta(minutes=3)), 'missing'),
            (replace(_frame(), observed13_at=None), 'missing'),
            (_frame(sw=float('nan')), 'missing'),
            (replace(_frame(), grid={}), 'missing')]:
        result = _single(frame)
        assert result['quality'] == quality, (result['quality'], result['solar_zenith_deg'])
        assert result['needs_observation'] and result['anomaly'] is None and result['consecutive'] == 0


def test_background_expands_and_does_not_fill_clouds_or_nearby_fires():
    frame = _frame(neighbours=(201., 200.))
    assert _single(frame)['quality'] == 'insufficient_background'
    assert _single(_frame(neighbours=(360., 272.)))['quality'] == 'insufficient_background'
    for x in range(97,104):
        for y in range(97,104):
            if max(abs(x-100),abs(y-100)) == 3:
                frame.grid[x,y] = 305., 302.
    result = _single(frame)
    assert result['background_radius_px'] == 3 and result['background_count'] == 24
    assert result['background07_k'] == 305.
    assert _single(_frame(sw=314., lw=295., neighbours=(309., 291.)))['quality'] == 'suspect'
    assert _single(_frame(sw=314., lw=295., neighbours=(285., 282.)))['anomaly'] is True


def test_registry_uses_footprint_and_uncertainty_across_dateline():
    registered = FixedHeatSource(-37.7,149.62, 0)
    sample = _frame()
    assert _single(sample, [registered])['quality'] == 'fixed_source'
    assert _single(replace(sample, uncertainty_m=500), [registered])['anomaly']
    assert _single(replace(sample, uncertainty_m=500), [replace(registered, radius_m=1500)])['anomaly'] is None
    assert _single(replace(sample, longitude=179.999),
                   [FixedHeatSource(-37.7, -179.999, 1)])['quality'] == 'fixed_source'


@pytest.mark.parametrize('change', [{'latitude': float('nan')}, {'uncertainty_m': 0}, {'cloud_masked': 'no'},
                                     {'longitude': 203}, {'observed_at': NIGHT.replace(tzinfo=None)},
                                     {'pixel':(True,1)}, {'latitude':0.,'longitude':-30.}])
def test_reject_bad_geometry_or_time(change):
    with pytest.raises(ValueError):
        _single(replace(_frame(), **change))


def test_continuity_uses_the_same_pixel_and_acquisition_order_only():
    samples = [_frame(NIGHT+timedelta(minutes=m)) for m in (0,10,20,30,40,60)]
    samples[3] = replace(samples[3], cloud_masked=True)
    states = assess_series(samples)
    assert [s['consecutive'] for s in states] == [1,2,3,0,1,1]
    assert [s['persistent'] for s in states] == [False,False,True,False,False,False]
    assert states[:3] == assess_series(samples[:3])
    for other in (samples[0], replace(samples[1],pixel=(100,101)), replace(samples[1], satellite='Himawari-9'),
                  replace(samples[1],latitude=-37.71)):
        with pytest.raises(ValueError):
            assess_series([samples[0], other])


@pytest.mark.parametrize('skew,expected', [
    ((-59,59,59,59),[1,1,2,3]), ((59,-59,-59,-59),[1,1,2,3]),
    ((0,60,0,-60),[1,2,3,4]), ((30,-30,30,-31),[1,2,3,1]),
])
def test_both_band_clocks_must_be_contiguous(skew,expected):
    frames = []
    for i,offset in enumerate(skew):
        stamp = NIGHT+timedelta(minutes=i*10)
        frames.append(replace(_frame(stamp), observed13_at=stamp+timedelta(seconds=offset)))
    rows = assess_series(frames)
    assert all(r['anomaly'] and r['quality']=='usable' for r in rows)
    assert [r['consecutive'] for r in rows] == expected
    assert [r['persistent'] for r in rows] == [n>=3 for n in expected]


def test_bad_historical_b13_clock_cannot_extend_run():
    from generic_agents.fire_thermal import consecutive_pair
    current = NIGHT+timedelta(minutes=10)
    east = timezone(timedelta(hours=8))
    assert consecutive_pair(NIGHT,NIGHT.astimezone(east).isoformat(),current,current)
    for bad in (None,'',NIGHT.replace(tzinfo=None).isoformat(),'not-a-time',NIGHT+timedelta(seconds=61)):
        assert not consecutive_pair(NIGHT,bad,current,current)


def test_absent_archives_never_manufacture_scan_times(tmp_path):
    info = replay.replay_region(tmp_path,day=True)
    assert len(info['missing']) == 10 and not info['observations']
    assert not any(info['scans'].values())
    (tmp_path/info['missing'][0]).write_bytes(b'not an HSD file')
    with pytest.raises(ValueError,match='Unexpected HSD'):
        replay.replay_region(tmp_path, day=True)


@pytest.mark.parametrize('day,key,peak', [(False,'HIMAWARI_SAMPLE_DIRECTORY',1),
                                          (True,'HIMAWARI_DAY_DIRECTORY',109)])
def test_pinned_archive(day,key,peak):
    if key not in os.environ:
        pytest.skip('Original HSD archive unavailable')
    info = replay.replay_region(Path(os.environ[key]), day=day)
    assert not info['missing'] and len(info['observations']) == 5
    rows = info['observations']
    assert all(r['daylight'] == ('day' if day else 'night') for r in rows)
    assert all(1800 < r['uncertainty_m'] < 2000 for r in rows)
    assert max(v['persistent'] for v in info['scans'].values()) == peak
    assert rows[2]['persistent']
    if not day:
        assert all(r['quality']=='possibly_obscured' and 'anomaly' not in r for r in rows[3:])

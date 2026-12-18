"""A fixed-site footprint can request another look but cannot cast a fire or all-clear vote."""
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from generic_agents.db import engine
from generic_agents.fire_fusion import combine, project, relate
from generic_agents.fire_thermal import FixedHeatSource, assess_series, attributes
from generic_agents.industry_worker import process_app
from generic_agents.models import now
from tests.test_fire_fusion import _context_grant
from tests.test_fire_thermal import NIGHT, _frame
from tests.test_industry_automation import smoke_app
from tests.test_industry_observation import _ingest, _sources
from tests.test_industry_preview import URL
from tests.test_setup_trial import _ok


def _fixed(*frames):
    first = frames[0]
    source = FixedHeatSource(first.latitude, first.longitude, 0)
    return assess_series(frames, fixed_sources=[source])


def _facts(attrs, stamp=NIGHT):
    return project('thermal_anomaly', attrs, stamp)


def _associate(facts, seconds=0, lat=-37.7):
    reading = dict(context=facts, observed_at=NIGHT.isoformat(), verdict='unknown')
    point = None if lat is None else dict(lat=lat, lon=149.6)
    relate(reading, point, SimpleNamespace(created_at=NIGHT + timedelta(seconds=seconds)))
    return reading


def test_hot_fixed_pixel_is_always_a_gap_including_three_repeated_scans():
    frames = [_frame(NIGHT + timedelta(minutes=m)) for m in (0, 10, 20)]
    assert assess_series(frames)[-1]['persistent']
    for frame, row in zip(frames, _fixed(*frames), strict=True):
        assert row['quality'] == 'fixed_source' and row['needs_observation']
        assert row['anomaly'] is None and not row['consecutive'] and not row['persistent']
        assert row['background_count'] == 16 and row['excess07_k'] == 35
        attrs = attributes(row)
        assert 'anomaly' not in attrs
        facts = _facts(attrs, frame.observed_at)
        assert facts['kind'] == 'gap' and facts['fixed_review'] and 'anomaly' not in facts
    # The dynamic night rule can pass even when the absolute threshold does not.
    row = _fixed(_frame(sw=315))[0]
    assert not row['absolute_candidate'] and _facts(attributes(row))['fixed_review']


def test_daylight_masks_and_sparse_or_noisy_background_cannot_raise_review():
    day = NIGHT - timedelta(hours=12)
    bright = _frame(day, sw=368.)
    assert _facts(attributes(_fixed(bright)[0]), day)['fixed_review']
    cases = [_frame(day), _frame(sw=292.), _frame(neighbours=None),
             replace(_frame(), cloud_masked=True), replace(_frame(), water_masked=True),
             replace(_frame(), observed13_at=NIGHT+timedelta(seconds=61))]
    for frame in cases:
        row = _fixed(frame)[0]
        facts = _facts(attributes(row), frame.observed_at)
        assert row['anomaly'] is None and row['needs_observation']
        assert facts['kind'] == 'gap' and not facts.get('fixed_review')
    noisy = _frame()
    noisy.grid.update({(x, y): (270. if (x+y)%2 else 300., 275.)
                       for x, y in noisy.grid if (x, y) != noisy.pixel})
    row = _fixed(noisy)[0]
    assert row['absolute_candidate'] and row['background_count'] == 16
    assert not _facts(attributes(row)).get('fixed_review')


@pytest.mark.parametrize('change', [
    {'anomaly': True}, {'anomaly': False}, {'persistent': True}, {'consecutive': 1},
    {'consecutive': False}, {'background_count': 11}, {'background_count': 17},
    {'background_radius_px': 4}, {'background_count': True}, {'background07_k': 275},
    {'background_delta_k': 6}, {'spread07_k': 10.01}, {'spread_delta_k': 12.},
    {'spread07_k': -1}, {'bt07_k': float('nan')}, {'bt13_k': float('inf')},
    {'bt13_k': True}, {'delta_k': 100}, {'excess07_k': 15}, {'excess_delta_k': 22},
    {'absolute_candidate': False}, {'glint_deg': -1}, {'solar_zenith_deg': 50},
    {'daylight': 'day'}, {'water_masked': True}, {'cloud_masked': True},
    {'observed13_at': (NIGHT + timedelta(seconds=60.001)).isoformat()},
    {'observed13_at': '2025-01-01T00:00:01'}, {'satellite_longitude': -100},
    {'satellite': 'unknown'}, {'latitude': True}, {'uncertainty_m': 10001},
])
def test_unverified_or_inconsistent_context_cannot_bypass_fixed_quality(change):
    values = attributes(_fixed(_frame())[0])
    values.update(change, fixed_review=True, context_alert=True, note='private')
    facts = _facts(values)
    assert facts['kind'] == 'gap' and 'private' not in str(facts)
    assert not _associate(facts).get('context_alert')


def test_review_needs_time_and_place_and_never_adds_a_confirmation_source():
    values = attributes(_fixed(replace(_frame(), observed13_at=NIGHT+timedelta(seconds=60)))[0])
    assert _facts(values, NIGHT+timedelta(seconds=1))
    assert _facts(values, NIGHT+timedelta(seconds=1.001)) is None
    facts = _facts(values)
    clear = [dict(findings={'field': 'clear'})]
    for delta in (-900, 900):
        aligned = _associate(facts, delta)
        assert aligned['context_alert'] and not aligned.get('persistent')
        assert '补充观测' in aligned['summary']
        result = combine([aligned], clear, None, has_location=True)
        assert result['conflict'] and result['sources'] == []
        assert any('固定热源' in reason for reason in result['reasons'])
        sensor = dict(source='sensor', verdict='alarm')
        result = combine([sensor, aligned, dict(aligned, persistent=True)], [], None, has_location=True)
        assert result['sources'] == ['烟雾传感器']
        assert len([x for x in result['reasons'] if '固定热源' in x]) == 1
    for item in (_associate(facts, -901), _associate(facts, 901), _associate(facts, lat=None),
                 _associate(facts, lat=-37.68)):
        assert not item.get('context_alert')
        assert not combine([item], clear, None, has_location=True)['conflict']


def test_fixed_overlap_reaches_workbench_without_alert_or_vote(client):
    _exercise_overlap(client)


def _exercise_overlap(client,inspect=None):
    app = smoke_app(client)
    principal, grants, sensor, _ = _sources(client, app)
    queue = URL + '/' + app['id'] + '/tasks'
    sat = _context_grant(client, sensor, 'fixed_heat', 'satellite', 'thermal_anomaly', 'consecutive')
    for grant in (sensor, sat):
        _ok(client.put(grants, json=grant))

    def tick():
        return process_app(principal.workspace_id, app['id'])

    # Real-time fixture: the sample must not be in twilight or the solar glint exclusion.
    stamp = now() - timedelta(seconds=1)
    for longitude in (115.314, 90., 140.7, 170.):
        sample = replace(_frame(stamp, sw=365.), latitude=26.202, longitude=longitude)
        values = attributes(_fixed(sample)[0])
        if _facts(values, stamp).get('fixed_review'):
            break
    else:
        pytest.fail('No clear-view test geometry')
    _ingest(client, sat, values)
    assert not tick()
    assert _ok(client.get(queue))['items'] == []
    _ingest(client, sensor, dict(smoke_concentration=88))
    assert tick()
    row, = _ok(client.get(queue))['items']
    path = queue + '/' + row['id']

    def evidence():
        return _ok(client.get(path))['incident_evidence']

    def locate(revision, lat):
        task = _ok(client.get(path))
        _ok(client.post(path+'/place', json=dict(version=task['version'], revision=revision,
            request_id=str(uuid4()), latitude=lat, longitude=longitude, reason='现场定位')))

    before = evidence()
    assert '请确认位置' in before['fusion']['title']
    assert any('待确认现场位置' in item['summary'] for item in before['items'])
    assert not any('固定热源' in r for r in before['fusion']['reasons'])
    locate(0, sample.latitude)
    engine().dispose()
    inside = evidence()
    assert '请确认位置' not in inside['fusion']['title']
    assert inside['fusion']['sources'] == ['烟雾传感器']
    assert any('固定热源' in r for r in inside['fusion']['reasons'])
    satellite, = [item for item in inside['items'] if item['source'] == '卫星热红外']
    assert satellite['use'] == '需补充观测' and '明显升温' in satellite['summary']
    assert satellite['verdict'] == 'unknown' and not satellite['triggered']
    assert inside['token'] != before['token'] and not tick()
    if inspect:
        inspect(app['id'],True)
    locate(1, sample.latitude + .1)
    outside = evidence()
    assert '请确认位置' not in outside['fusion']['title']
    assert not any('固定热源' in r for r in outside['fusion']['reasons'])
    assert any('未覆盖' in item['summary'] for item in outside['items'])
    locate(2, sample.latitude)
    _ok(client.put(grants, json=dict(sat, version=1, bound=False)))
    engine().dispose()
    revoked = evidence()
    assert '请确认位置' not in revoked['fusion']['title']
    assert not any(item['source'] == '卫星热红外' for item in revoked['items'])
    assert revoked['fusion']['sources'] == ['烟雾传感器']
    assert len(_ok(client.get(queue))['items']) == 1
    if inspect:
        inspect(app['id'],False)

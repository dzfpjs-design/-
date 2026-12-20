"""Visibility is evidence about viewing conditions. It cannot confirm or dismiss a fire."""
from datetime import timedelta

import pytest

from generic_agents.fire_fusion import combine,project
from generic_agents.models import now
from tests.test_fire_fusion import _read


@pytest.mark.parametrize('meters',[True,'600',-999,200001,float('nan'),float('inf')])
def test_invalid_optional_visibility_does_not_hide_real_wind_and_humidity(meters):
    values = dict(wind_m_s=10, humidity_pct=27)
    stamp = now()
    assert project('fire_weather',dict(values,visibility_m=meters),stamp)==project('fire_weather',values,stamp)


def test_station_visibility_can_only_request_additional_checks():
    stamp = now()
    values = dict(wind_m_s=7.2,humidity_pct=97,visibility_m=80)
    weather = _read('fire_weather',values,stamp,stamp)
    assert '能见度 80 米' in weather['summary']
    first = combine([weather],[],None,has_location=True)
    assert not first['sources'] and not first['conflict'] and not weather['exposure']
    assert any('能见度' in s for s in first['reasons'])
    camera = dict(verdict='alarm',source='camera',coverage='inside')
    result = combine([weather,camera],[{'findings':{'field':'clear'}}],None,has_location=True)
    assert result['sources']==['摄像头'] and result['conflict']
    both = _read('fire_weather',dict(values,wind_m_s=10),stamp,stamp)
    result = combine([both,camera],[],None,has_location=True)
    assert result['sources']==['摄像头'] and any('低湿' in r for r in result['reasons'])
    assert any('能见度' in r for r in result['reasons'])
    for alternative in (_read('fire_weather',dict(values,visibility_m=1000),stamp,stamp),
                        _read('fire_weather',values,stamp-timedelta(seconds=901),stamp),
                        dict(weather,review_only=True)):
        result = combine([alternative,camera],[],None,has_location=True)
        assert result['sources']==['摄像头'] and not result['reasons']


def test_concurrent_stations_contribute_independent_conditions_in_any_order():
    from itertools import permutations

    stamp = now()
    basic = dict(wind_m_s=2, humidity_pct=70, visibility_m=2000)
    observations = [_read('fire_weather', dict(basic, **extra), stamp, stamp)
                    for extra in ({}, {'wind_m_s': 9}, {'visibility_m': 300})]
    for ordered in permutations(observations):
        result = combine([*ordered, *ordered], [{'findings': {'field': 'clear'}}],
                         None, has_location=True)
        assert not result['sources'] and not result['conflict']
        assert sum('较强风' in r for r in result['reasons']) == 1
        assert sum('能见度' in r for r in result['reasons']) == 1
    stale = _read('fire_weather', dict(basic, wind_m_s=9), stamp - timedelta(seconds=901), stamp)
    ignored = [observations[0], stale, dict(observations[2], review_only=True)]
    assert not combine(ignored, [], None, has_location=True)['reasons']

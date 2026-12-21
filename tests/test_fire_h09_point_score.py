"""Replay an isolated point. Optional originals are the previously opened H09 review cases."""
import bz2
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import struct

import pytest

from generic_agents.fire_hsd import segment_number
from generic_agents.fire_thermal import assess_series
from scripts.fire_h09_point_score import score
from tests.test_fire_hsd import HERE, SLOT, LENGTHS, _blob, _raw, _read


def pair(root, slot=SLOT, segment=3):
    return tuple(root/f'HS_H09_{slot:%Y%m%d_%H%M}_B{b:02d}_FLDK_R20_S{segment:02d}10.DAT.bz2'
                 for b in (7, 13))


def check_unknown(data, state):
    assert data['quality'] == state and data['anomaly'] is None
    assert all(data[k] is None for k in ('pixel', 'observed_at', 'observed13_at', 'bt07_k', 'bt13_k', 'delta_k'))
    assert data['reason'] and '/' not in data['reason']
    json.dumps(data, allow_nan=False)


def test_single_scan_matches_decoder_and_uses_both_actual_clocks(tmp_path):
    a, b = pair(tmp_path)
    a.write_bytes(_blob(7))
    b.write_bytes(_blob(13))
    sample = _read()
    reference, = assess_series([sample])
    result = score(tmp_path, SLOT, *HERE)
    assert result['pixel'] == list(sample.pixel)
    assert result['observed13_at'] == sample.observed13_at.isoformat()
    assert SLOT < datetime.fromisoformat(result['observed_at']) < sample.observed13_at
    assert not {'consecutive', 'persistent'} & result.keys()
    assert result['anomaly'] is True
    for name, value in result.items():
        if name not in ('pixel', 'observed13_at'):
            assert value == reference.get(name)
    assert json.loads(json.dumps(result, allow_nan=False)) == result


@pytest.mark.parametrize('slot', [SLOT.replace(tzinfo=None), SLOT.replace(second=1), SLOT.replace(minute=1),
                                  SLOT.astimezone(timezone(timedelta(hours=8)))])
def test_rejects_invalid_slot_before_reading(tmp_path, slot):
    check_unknown(score(tmp_path, slot, *HERE), 'invalid_slot')


def test_invalid_location_and_missing_or_wrong_files(tmp_path):
    check_unknown(score(tmp_path, SLOT, float('nan'), HERE[1]), 'invalid_point')
    a, b = pair(tmp_path)
    a.write_bytes(_blob(7))
    check_unknown(score(tmp_path, SLOT, *HERE), 'missing')
    for bad in (b'bad', _blob(13)[:-5], _blob(7)):
        b.write_bytes(bad)
        check_unknown(score(tmp_path, SLOT, *HERE), 'invalid')
    other = SLOT + timedelta(minutes=10)
    c, d = pair(tmp_path, other)
    c.write_bytes(_blob(7))
    d.write_bytes(_blob(13))
    check_unknown(score(tmp_path, other, *HERE), 'invalid')


@pytest.mark.parametrize('latitude, expected', [(-31., 8), (-35., 9)])
def test_use_only_the_matching_australian_segment(tmp_path, latitude, expected):
    assert segment_number(latitude, 149.2) == expected
    a, b = pair(tmp_path, segment=expected)
    for band, file in zip((7, 13), (a, b), strict=True):
        file.write_bytes(_blob(band))
    check_unknown(score(tmp_path, SLOT, latitude, 149.2), 'invalid')


@pytest.mark.parametrize('band', [7, 13])
def test_solar_risk_does_not_become_negative(tmp_path, band):
    for n, file in zip((7, 13), pair(tmp_path), strict=True):
        raw = bytearray(_raw(n))
        if n == band:
            raw[3+75] = 0x40
        file.write_bytes(bz2.compress(raw))
    check_unknown(score(tmp_path, SLOT, *HERE), 'solar_interference')


def test_band_skew_does_not_become_a_reading(tmp_path):
    a, b = pair(tmp_path)
    a.write_bytes(_blob(7))
    raw = bytearray(_raw(13))
    first = sum(LENGTHS[:8])+3
    for addr in (3+43, 3+51, first+4, first+14, first+24, first+34):
        stamp, = struct.unpack_from('<d', raw, addr)
        struct.pack_into('<d', raw, addr, stamp+61/86400)
    b.write_bytes(bz2.compress(raw))
    check_unknown(score(tmp_path, SLOT, *HERE), 'invalid')


@pytest.mark.skipif(not os.getenv('GA_H09_ARCHIVE'), reason='Requires opened H09 review archive')
@pytest.mark.parametrize('case, pin', [
    ('grampians', '448042649e5f74347fc65b87feb82e3c0f1f87841f6dd2c9ddad5bde1afc881c'),
    ('nannup', 'b8c7875ec6a1a1a46b3a5b9861835193f8559906ea0d61b7b2e68c9e6ddd4ecb'),
    ('nannup-nearby', '80794fc491d27e3ad1503b2f3f6226307bd3fe202366224ad8210c7a43a5762e'),
])
def test_offline_matches_each_original_without_temporal_votes(case, pin):
    root = Path(os.environ['GA_H09_ARCHIVE'])
    raw = (root/(case+'.json')).read_bytes()
    assert sha256(raw).hexdigest() == pin
    data = json.loads(raw)
    for scan in data['scans']:
        slot = datetime.fromisoformat(scan['slot'])
        for key, path in zip(('b07', 'b13'), pair(root, slot, data['segment']), strict=True):
            assert scan[key]['file'] == path.name
            assert scan[key]['sha256'] == sha256(path.read_bytes()).hexdigest()
        result = score(root, slot, data['latitude'], data['longitude'])
        assert result['pixel'] == data['pixel']
        for field in ('observed_at', 'observed13_at', 'quality', 'daylight', 'bt07_k', 'bt13_k', 'delta_k', 'anomaly'):
            assert result[field] == scan[field]
        assert '连续' not in result['reason']

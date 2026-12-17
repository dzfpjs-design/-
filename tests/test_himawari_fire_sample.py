"""Run with HIMAWARI_SAMPLE_DIRECTORY set for the pinned NOAA archive replay."""
import os
from pathlib import Path

import pytest

from scripts.himawari_fire_sample import episode, load, replay, source


def _window(values):
    return episode([dict(observed_at=f'2019-12-30T14:{i*10:02}:00+00:00', anomaly=value)
                    for i, value in enumerate(values)])


def test_replay_gaps_are_not_clearance():
    assert _window([True, True, None, True])['anomaly'] is None
    assert _window([True, True, False])['continuity'] == 'intermittent'
    assert _window([False, False, False])['anomaly'] is False
    assert _window([True, True, True, None])['anomaly'] is True
    assert episode([dict(observed_at=f'2019-12-30T14:{i:02}:00+00:00', anomaly=True)
                    for i in (0, 10, 30)])['consecutive'] == 2


def test_offline_miss_and_digest_check(tmp_path):
    sample = replay(tmp_path)
    assert sample['anomaly'] is None and sample['continuity'] == 'insufficient'
    assert sample['latitude'] is None and sample['observed_at'] is None
    assert all(f['quality'] == 'missing' for f in sample['frames'])
    (tmp_path / source('1410', 7)['name']).write_bytes(b'corrupt')
    with pytest.raises(ValueError, match='SHA-256'):
        load(tmp_path, '1410', 7, False)


@pytest.mark.skipif(not os.getenv('HIMAWARI_SAMPLE_DIRECTORY'), reason='NOAA HSD files not supplied')
def test_archive_radiometry_and_location():
    sample = replay(Path(os.environ['HIMAWARI_SAMPLE_DIRECTORY']))
    assert sample['continuity'] == 'persistent' and sample['anomaly'] is True
    assert sample['latitude'] == pytest.approx(-37.71083, abs=0.001)
    assert sample['longitude'] == pytest.approx(149.63178, abs=0.001)
    assert sample['observed_at'].startswith('2019-12-30T14:18:55')
    assert [f['box_hot_pixels'] for f in sample['frames']] == [26, 30, 6, 0, 0]
    peak = sample['frames'][1]
    assert peak['count07'] == 2021 and peak['count13'] == 2354
    assert peak['bt07_k'] == pytest.approx(394.502, abs=.002)
    assert peak['delta_k'] == pytest.approx(120.113, abs=.002)
    assert all(f['anomaly'] is None and f['quality'] == 'possibly_obscured'
               for f in sample['frames'][-2:])

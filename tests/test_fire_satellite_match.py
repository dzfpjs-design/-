"""Unit checks plus an opt-in replay against the digest-pinned 2019/2020 files."""
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from scripts.fire_satellite_match import _firms, evaluate, grid_cell, match, select, summarize
from scripts.himawari_fire_sample import Segment

PROJECTION = (140.7, 20466275, 20466275, 2750.5, 2750.5, 42164., 6378.137, 6356.7523)
DAY = '2020-01-04'
BOX = (3051, 3101, 4532, 4582)


@pytest.mark.parametrize('x,y', [(3051, 4532), (3101, 4582), (3107, 4582), (3157, 4632)])
def test_cell_containment_and_subpixel_boundaries(x, y):
    header = Segment.__new__(Segment)
    header.projection = PROJECTION
    assert grid_cell(PROJECTION, *header.coordinates(x+.49, y-.49)) == (x, y)
    assert grid_cell(PROJECTION, *header.coordinates(x+.51, y-.51)) == (x+1, y-1)


def _row(clock, confidence='n', sat='N', kind='0', latitude='-35.807493'):
    return [latitude, '148.731337', '326', '0.3', '0.4', DAY, clock, sat,
            'VIIRS' if sat == 'N' else 'MODIS', confidence, '2', '300', '1.5', 'D', kind]


@pytest.mark.parametrize('platform,low,nominal,high', [('N', 'l', 'n', 'h'), ('Aqua', '29', '30', '80')])
def test_confidence_type_bounds_and_repeated_reference_centres(platform, low, nominal, high):
    rows = [_row('0359'), _row('0400', low, platform), _row('0400', nominal, platform),
            _row('0401', high, platform), _row('0401', high, platform, kind='2'),
            _row('0401', high, platform, latitude='-21.0'), _row('0402')]
    cells, counts = select(rows, DAY, platform, '0400', '0401', PROJECTION, BOX)
    assert counts == dict(in_area=4, other_type=1, low_confidence=1, accepted=2)
    assert list(cells) == [(3100, 4537)]
    assert len(cells[3100, 4537]) == 2
    with pytest.raises(ValueError, match='完整覆盖'):
        select(rows[:-1], DAY, platform, '0400', '0401', PROJECTION, BOX)


def test_time_limit_uses_all_reference_centres_and_retains_quality_gaps():
    header = Segment.__new__(Segment)
    header.projection = PROJECTION
    stamp = datetime(2020, 1, 4, 4, tzinfo=timezone.utc)
    cells = {(3100, 4537): [(stamp, 1)], (3100, 4538): [(stamp, 1), (stamp-timedelta(seconds=1), 2)]}
    at_limit = stamp + timedelta(minutes=6)
    scans = [({y: (at_limit, at_limit) for y in (4537, 4538)}, {})]
    result = summarize(match(cells, scans, header))
    assert result['paired'] == 1 and result['available'] == result['hits'] == 0
    assert result['quality'] == {'missing': 1, 'time_gap': 1}
    assert summarize(match(cells, [], header))['quality'] == {'no_scan': 2}
    assert summarize([])['max_seconds'] is None


def test_missing_or_damaged_reference_has_no_automatic_fallback(tmp_path):
    name = 'modis_2019_Australia.csv'
    with pytest.raises(FileNotFoundError):
        _firms(tmp_path, name, False)
    (tmp_path / name).write_bytes(b'wrong')
    with pytest.raises(ValueError, match='文件校验未通过'):
        _firms(tmp_path, name, False)


@pytest.mark.skipif(not os.getenv('GA_FIRE_SATELLITE_MATCH'), reason='requires NASA and NOAA archive files')
def test_real_external_reference_replay():
    data = evaluate(Path(os.environ['GA_FIRE_SATELLITE_MATCH']))
    counts = [(item['filtering']['accepted'], item['summary']['paired'], item['summary']['hits'],
               item['summary']['persistent']) for item in data.values()]
    assert counts == [(51, 22, 0, 0), (0, 0, 0, 0), (0, 0, 0, 0),
                      (3146, 360, 180, 120), (1010, 314, 194, 134)]
    assert all((item['summary']['max_seconds'] or 0) < 295 for item in data.values())


@pytest.mark.skipif(not os.getenv('GA_FIRE_SATELLITE_NIGHT'), reason='requires adjacent HSD scans')
def test_night_failure_diagnosis_reproduces_independent_high_confidence_misses():
    from scripts.fire_satellite_match_night import diagnose

    report = diagnose(Path(os.environ['GA_FIRE_SATELLITE_NIGHT']))
    stats = report['summary']
    assert (stats['high_records'], stats['high_cells']) == (42, 17)
    assert stats['failed']['b07'] == 20 and stats['failed']['contrast'] == 22
    assert stats['spatial']['1300']['region'] == 0
    assert [record['matched'] for record in stats['spatial'].values()] == [3, 3, 0, 1, 7]
    for entry in report['details']:
        assert all(r['offset_m'] <= entry['radius_m'] for r in entry['reference'])
        if any(r['confidence'] >= 80 for r in entry['reference']):
            assert 'b07' in entry['diagnostic']['failed']
        assert entry['frames'][2]['quality'] in ('usable', 'suspect')

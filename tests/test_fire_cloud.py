"""Nighttime reference checks. Real data are opt-in and remain outside Git."""
from pathlib import Path
import os

import pytest

from scripts.fire_cloud_evaluate import evaluate, spectral_support, supplemental
from scripts.fire_cloud_sources import CloudFile, OBJECTS, PAGES, BLOCK


def test_cloudy_and_clear_indications_never_issue_or_suppress_alerts():
    for quality in ('usable', 'suspect', 'possibly_obscured'):
        for cloud in (-128, 0, 1, 2, 3):
            result = supplemental(dict(anomaly=True, quality=quality), cloud, 0, [True]*3)
            assert result['alert'] and not result['uncertain'] and not result['revisit']
            other = supplemental(dict(anomaly=False, quality=quality), cloud, 0, [False]*3)
            assert not other['alert'] and not other['revisit']
            assert other['uncertain'] == (quality == 'usable' and cloud in (2, 3))
            assert other['cloudy'] == (quality == 'possibly_obscured' or cloud in (2, 3))


def test_low_quality_mask_cannot_manufacture_a_gap():
    row = supplemental(dict(anomaly=False, quality='usable'), 3, -128, [False]*3)
    assert not row['cloudy'] and not row['uncertain']


def test_supplement_requires_an_excess_against_background_and_repeated_current_support():
    frame = dict(anomaly=False, quality='usable')
    grid = {(x, y): (270., 240.) for x in range(-5, 6) for y in range(-5, 6)}
    assert not spectral_support(grid, 0, 0)
    grid[0, 0] = (300., 240.)
    assert spectral_support(grid, 0, 0)
    assert not spectral_support({(0, 0): grid[0, 0]}, 0, 0)
    for evidence in ([False, False, True], [True, True, False]):
        assert not supplemental(frame, 3, 0, evidence)['revisit']
    review = supplemental(frame, 3, 0, [True, False, True])
    assert review['revisit'] and not review['alert']


def test_corrupt_hdf_chunk_prevents_processing_before_open(tmp_path):
    key = next(iter(OBJECTS))
    folder = tmp_path / key
    folder.mkdir()
    for number in PAGES[key][0].split():
        (folder / f'{int(number)*BLOCK}.bin').write_bytes(bytes(BLOCK))
    with pytest.raises(ValueError, match='云产品分块'):
        CloudFile(tmp_path, key)


@pytest.mark.skipif(not os.getenv('GA_CLOUD_REPLAY'), reason='requires NOAA, NASA and coast archives')
def test_independent_dates_held_out_cloud_and_open_ocean():
    from scripts.fire_cloud_alignment import check

    directory = Path(os.environ['GA_CLOUD_REPLAY'])
    previous = Path(os.environ['GA_FIRE_SATELLITE_MATCH'])
    data = evaluate(directory, previous)
    night = data['development']['stats']['positive']
    assert night['cells'] == night['mod06_cloud'] == night['cloudy'] == 22
    assert night['alert'] == night['cold'] == 0 and night['uncertain'] == 20
    for key, total, alerts, review, nearby in (('comparison_1', 55, 7, 4, 3), ('comparison_2', 56, 22, 0, 0)):
        case = data[key]
        positive = case['stats']['positive']
        assert (positive['cells'], positive['alert'], positive['revisit']) == (total, alerts, review)
        assert sum(r['revisit'] and not r['reference_count'] for r in case['region']) == nearby
        for group in ('ocean', 'unconfirmed'):
            assert case['stats'][group]['alert'] == case['stats'][group]['revisit'] == 0
        assert case['stats']['ocean']['cells'] == 1369
    registration = check(directory, previous)
    assert [r['points'] for r in registration.values()] == [51, 109, 111]
    assert all(r['compared'] == r['points'] and r['median_abs_k'] <= 1.2 for r in registration.values())

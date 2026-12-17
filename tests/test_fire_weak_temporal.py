"""Offline source quality controls and frozen separate-date replay."""
import os
from pathlib import Path

import pytest

from scripts import fire_weak_causes as causes
from scripts import fire_weak_cloud as cloud
from scripts import fire_weak_following as following
from scripts import fire_weak_temporal as temporal
from scripts.himawari_fire_sample import Segment


def _shoulder(centre, neighbor):
    grid = {(x, y): (290., 287.) for x in range(-5, 6) for y in range(-5, 6)}
    grid[0, 0] = centre
    grid[1, 0] = neighbor
    return grid


def test_neighbor_cannot_trigger_without_same_cell_repeat():
    quiet = _shoulder((290., 287.), (330., 287.))
    warm = _shoulder((296., 287.), (330., 287.))
    assert temporal.off_peak([warm, quiet, warm], 0, 0)['score'] >= 4
    assert temporal.off_peak([quiet, quiet, warm], 0, 0) is None
    assert temporal.off_peak([warm, warm, quiet], 0, 0) is None
    assert temporal.off_peak([{}, warm, warm], 0, 0) is None


def test_cooling_or_missing_data_cannot_rescue_a_peak():
    low = _shoulder((290., 270.), (330., 280.))
    assert temporal.off_peak([low]*3, 0, 0) is None
    peak = _shoulder((300., 270.), (310., 300.))
    assert temporal.off_peak([peak]*3, 0, 0) is None


def test_reference_does_not_use_detector_or_radiance_to_define_a_single():
    header = Segment.__new__(Segment)
    header.projection = (140.7, 20466275, 20466275, 2750.5, 2750.5, 42164., 6378.137, 6356.7523)
    spec = temporal.prior.NEW[0]
    def record(x, confidence, kind):
        return [*map(str, header.coordinates(x, 4420)), '300', '1.0', '1.4', spec[0],
                spec[3], spec[1], 'MODIS', confidence, '6', '287', '10', 'N', kind]
    rows = [record(3000, '30', '0'), record(3000, '100', '0'),
            record(3001, '29', '0'), record(3001, '90', '2'),
            record(3110, '95', '0'), record(3111, '95', '0')]
    refs = causes.reference(rows, header.projection, spec, temporal.prior.AREA)
    assert list(refs) == [(3000, 4420)] and len(refs[3000, 4420]) == 2
    assert 5 < causes.size_km2(header, 3000, 4420) < 7


def test_corrupt_pages_fail_before_untrusted_hdf_is_opened(tmp_path):
    key = next(iter(cloud.PAGES))
    folder = tmp_path / key
    folder.mkdir()
    index = int(cloud.PAGES[key][0].split()[0])*cloud.BLOCK
    (folder / f'{index}.bin').write_bytes(b'incomplete')
    with pytest.raises(ValueError, match='掩膜分块不完整'):
        cloud.Mask(tmp_path, key, False)


def test_chronology_and_review_budgets_are_predeclared():
    prior_days = {row[0] for row in temporal.prior.TRAIN + temporal.prior.NEW}
    assert prior_days.isdisjoint({row[0] for row in temporal.UNSEEN})
    assert len(temporal.PINS) == 12 and len(following.HASHES) == 4


@pytest.mark.skipif(not os.getenv('GA_FIRE_WEAK_AUDIT'), reason='requires pinned satellite inputs')
def test_complete_audit_and_future_scan_do_not_change_the_denominator():
    previous = Path(os.environ['GA_FIRE_SATELLITE_MATCH'])
    clouds = Path(os.environ['GA_CLOUD_REPLAY'])
    fresh = Path(os.environ['GA_FIRE_WEAK'])
    directory = Path(os.environ['GA_FIRE_WEAK_AUDIT'])
    data = causes.evaluate(previous, clouds, fresh, directory)
    rows = sum(data['rows'].values(), [])
    assert len(rows) == 123 and sum(r['alert'] for r in rows) == 3
    assert sum(r['mask'] == 0 for r in rows) == 82
    assert data['summary']['outcomes']['no_compact_peak'] == 99
    assert not any(r['rail'] for r in rows)
    assert all(abs(r['seconds']) < 116 for r in rows)
    details = following.run(directory)
    assert details['strata']['all']['missed_above_310_after'] == 0
    assert details['strata']['all']['missed_clear_both'] == 39
    assert sum(not r['alert'] for r in details['samples']) == 120


@pytest.mark.skipif(not os.getenv('GA_FIRE_WEAK_AUDIT'), reason='requires new overpass segments')
def test_independent_pairing_safeguards_the_original_primary_path():
    previous = Path(os.environ['GA_FIRE_SATELLITE_MATCH'])
    clouds = Path(os.environ['GA_CLOUD_REPLAY'])
    fresh = Path(os.environ['GA_FIRE_WEAK'])
    directory = Path(os.environ['GA_FIRE_WEAK_AUDIT']) / '留出'
    result = temporal.evaluate(previous, clouds, fresh, directory, 'independent')
    for row, original_hits, peak25, expanded in zip(result, (2, 0), (3, 1), (2, 2), strict=True):
        assert row['primary']['single_hits'] == original_hits
        policies = row['strategies']
        assert policies['peak25']['extra']['single_hits'] == peak25
        assert policies['expanded']['extra']['single_hits'] == expanded
        assert policies['expanded']['extra']['cells'] == policies['peak25']['extra']['cells'] == 25
        assert policies['expanded']['locations'][:20] == policies['original']['locations']
        assert row['sea']['checks'] == row['sea']['alarms'] == 0
    assert sum(row['primary']['single_total'] for row in result) == 69
    assert sum(row['strategies']['expanded']['combined']['groups']['matched'] for row in result) == 40

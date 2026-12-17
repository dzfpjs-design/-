"""No live reporting or requests. Real archives are opt-in."""
import json
import os
from pathlib import Path

import pytest

from scripts import fire_weak_eval as evaluation
from scripts import fire_weak_signal as weak


def _grid(centre, background=(285., 284.)):
    grid = {(x, y): background for x in range(-5, 6) for y in range(-5, 6)}
    grid[0, 0] = centre
    return grid


def test_stable_anomaly_and_local_temperature_jump_are_distinct():
    ambient = _grid((285., 284.))
    peak = _grid((292., 284.))
    steady = weak.rank(weak.features([peak, peak, peak], 0, 0))
    warming = weak.rank(weak.features([ambient, ambient, peak], 0, 0))
    assert steady['repeat'] > weak.MIN_SCORE and steady['rise'] == 0
    assert warming['rise'] > weak.MIN_SCORE and warming['repeat'] == 0
    assert steady['score'] == warming['score']


def test_lw_cooling_alone_can_create_spatial_but_not_temporal_support():
    before = _grid((292., 291.))
    after = _grid((292., 270.))
    evidence = weak.rank(weak.features([before, before, after], 0, 0))
    assert evidence['spatial'] > weak.MIN_SCORE
    assert evidence['score'] == 0 and not weak.nominate({(0, 0): evidence}, set(), night=True)


def test_common_mode_shift_is_removed_before_scoring_local_growth():
    before = _grid((285., 284.))
    current = _grid((288., 276.), background=(286., 276.))
    local = weak.features([before, before, current], 0, 0)
    assert local['growth'] == pytest.approx([2/.75, 2/.75])
    assert weak.rank(local)['score'] < weak.MIN_SCORE


def test_missing_spectral_support_and_contaminated_neighborhood():
    peak = _grid((302., 283.))
    assert weak.features([peak, peak], 0, 0) is None
    assert weak.features([{}, peak, peak], 0, 0) is None
    assert weak.features([peak, peak, _grid((float('nan'), 270.))], 0, 0) is None
    sparse = {k: v for k, v in peak.items() if max(map(abs, k)) < 3}
    assert weak.features([sparse, peak, peak], 0, 0) is None


def test_cap_and_nonmaximal_duplicates_do_not_mutate_primary_alerts():
    candidates = {(i, 0): dict(score=30-i/10) for i in range(80)}
    primary = {(0, 0)}
    assert weak.nominate(candidates, primary, night=False) == []
    assert weak.nominate(candidates, primary, night=True) == [(x, 0) for x in range(2, 41, 2)]
    assert primary == {(0, 0)}


def test_development_and_holdout_are_separate_dates():
    assert {r[0] for r in evaluation.NEW}.isdisjoint(r[0] for r in evaluation.TRAIN)


@pytest.mark.skipif(not os.getenv('GA_FIRE_WEAK'), reason='requires pinned NASA and NOAA inputs')
def test_held_out_night_time_windows_against_independent_terra_and_aqua():
    previous = Path(os.environ['GA_FIRE_SATELLITE_MATCH'])
    clouds = Path(os.environ['GA_CLOUD_REPLAY'])
    fresh = Path(os.environ['GA_FIRE_WEAK'])
    results = evaluation.evaluate(previous, clouds, fresh, 'holdout')
    for day, total, primary, count, exact, extra, all_extra, far in (
            ('2019-12-29', 39, 3, 17, 9, 2, 2, 2), ('2020-01-02', 84, 0, 20, 14, 0, 8, 0)):
        case = results[day]
        main, queues = case['primary'], case['queues']
        assert case['eligible'] == 72790
        assert (main['single_total'], main['single_hits']) == (total, primary)
        assert case['marine'] == dict(eligible=1369, independent=0, primary=0, nominated=0)
        assert queues['score']['added']['cells'] == count
        assert queues['score']['added']['exact'] == exact
        assert queues['score']['added']['far'] == far
        assert queues['score']['outside_old']['single_hits'] == extra
        assert queues['score']['after']['single_hits'] == primary + extra
        assert queues['score_all']['outside_old']['single_hits'] == all_extra
        for suffix in ('', '_all'):
            def picks(key):
                return {(p['x'], p['y']) for p in queues[key + suffix]['picks']}
            assert picks('score') == picks('repeat')


@pytest.mark.skipif(not os.getenv('GA_FIRE_WEAK'), reason='requires original daytime HSD inputs')
def test_actual_daylight_pixels_preserve_all_primary_alerts_without_extra_candidates():
    previous = Path(os.environ['GA_FIRE_SATELLITE_MATCH'])
    day, box, passes = evaluation.polar.CASES[-1]
    originals = json.loads((previous / 'matched.json').read_bytes())
    for row, expected in zip(passes, (180, 194), strict=True):
        platform, start, last, slots = row
        base, scans = evaluation.objects._read_scans(previous, day, slots, box)
        active, candidates, _, _ = evaluation.predict(base, scans, box)
        assert not candidates
        point_map = next(v for k, v in originals.items() if k.startswith(day+' '+start))
        matches = {(r['x'], r['y']) for r in point_map['cells'] if r['anomaly'] is True}
        assert len(matches) == expected
        assert {(r['x'], r['y']) for r in point_map['cells'] if (r['x'], r['y']) in active} == matches
        unfiltered = {(x, y) for x in range(box[0], box[1]+1) for y in range(box[2], box[3]+1)
                      if evaluation._frame(base, scans[slots[-1]], x, y)['anomaly'] is True}
        assert active == unfiltered

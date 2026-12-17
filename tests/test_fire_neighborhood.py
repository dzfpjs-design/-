"""Regression checks for the offline nocturnal spatial footprint experiment."""
import json
import os
from pathlib import Path

import pytest

from scripts import fire_neighborhood_compare as paired
from scripts import fire_neighborhood_data as data
from scripts import fire_neighborhood_eval as replay
from scripts import fire_neighborhood_signal as signal
from scripts import fire_neighborhood_pins as pins


def test_acquisitions_are_pinned_separate_and_past_only():
    dates = [spec[0] for spec in data.DEV + data.HOLDOUT]
    assert len(set(dates)) == len(dates) == 17
    assert max(r[0] for r in data.DEV) < min(r[0] for r in data.HOLDOUT)
    assert len(pins.PINS) == 60
    assert len(pins.TILES) == 34
    for day, _, slots, *_ in data.HOLDOUT:
        assert len(slots) == 3 and sorted(slots) == list(slots)
        for slot in slots:
            for band in ('07', '13'):
                name = f"HS_H08_{day.replace('-', '')}_{slot}_B{band}_FLDK_R20_S0910.DAT.bz2"
                assert len(pins.PINS[name]) == 64


def test_chronic_sources_cannot_be_inferred_from_current_or_future_labels():
    assert replay.recurrent({'01': [(2, 3), (2, 3)], '02': [(2, 3)], '03': [(2, 4)]}, '02') == set()
    assert replay.recurrent({'01': [(2, 3)], '02': [(2, 3)], '03': [(2, 4)]}, '03') == {(2, 3)}


def test_equal_review_cost_daylight_and_collisions():
    active = {(14, 14)}
    scores = {(14, 13): {'blend': 3}, (9, 9): {'blend': 2}, (9, 10): {'blend': 1}}
    assert signal.pick(scores, active, 2, 'blend', night=False) == []
    assert signal.pick(scores, active, 0, 'blend') == []
    assert replay.equal_budget(scores, active, [(6, 6), (2, 2)], 'blend') == ([(9, 9), (6, 6)], 1)
    # A conflicting suggestion cannot displace two old recommendations.
    old = [(8, 9), (10, 9)]
    assert replay.equal_budget(scores, active, old, 'blend') == (old, 2)


def test_positive_only_kernel_detects_cold_small_pattern_not_uniform_or_transient():
    np = pytest.importorskip('numpy')
    x, y = data.X0+10, data.Y0+10
    box = x, x, y, y
    cube = np.full((3, 2, 21, 21), 270., dtype=np.float32)
    cube[:, 0, 10:12, 9:11] += [[2., 4.], [2., 4.]]
    footprint = signal.learn_day(cube, {(x, y)})
    kernel = signal.template([footprint])
    assert np.count_nonzero(kernel) == 4
    assert signal.candidates(cube, box, kernel)[x, y]['blend'] > 0
    for variant in ('single', 'neighbor_only', 'missing', 'homogeneous', 'common'):
        trial = cube.copy()
        if variant == 'single':
            trial[:2] = 270.
        if variant == 'neighbor_only':
            trial[:, 0, 10, 10] = 270.
        if variant == 'missing':
            trial[-1, 0, 14, 14] = np.nan
        if variant == 'homogeneous':
            trial[:, 0] = 274.
        if variant == 'common':
            trial[:, 1] = trial[:, 0]
        assert signal.candidates(trial, box, kernel) == {}
    with pytest.raises(ValueError):
        signal.learn_day(cube, set())
    with pytest.raises(ValueError):
        signal.template([np.zeros((5, 5))])


def test_unobserved_clouds_are_not_clear_and_max_frp_is_used():
    labels = {(1, 1): [(0, 29), (1, 30)], (4, 4): [(0, 14)], (9, 9): [(0, 1)]}
    class Base:
        @staticmethod
        def coordinates(x, y):
            return x, y
    groups = replay.strata(labels, Base(), lambda x, y: 20 if x != 4 else None)
    assert groups['weak_clear'] == {(9, 9)}
    assert groups['unknown'] == {(4, 4)}
    assert groups['weak'] == {(4, 4), (9, 9)}


def test_persisted_heldout_results_and_actual_scene():
    """Set GA_FIRE_NEIGHBORHOOD to the four private argument paths separated by os.pathsep."""
    if not os.environ.get('GA_FIRE_NEIGHBORHOOD'):
        pytest.skip('需要库外的四个回放目录')
    paths = tuple(map(Path, os.environ['GA_FIRE_NEIGHBORHOOD'].split(os.pathsep)))
    out = paths[0]/'independent'
    rows = [json.loads((out/f'{spec[0]}.review.json').read_text()) for spec in data.HOLDOUT]
    summary = replay.aggregate(rows)
    assert summary == json.loads((out/'totals.json').read_text())
    deltas = paired.compare(out)
    assert (deltas['improved'], deltas['worse']) == (8, 2)
    assert (deltas['single_all_gained'], deltas['single_all_lost']) == (43, 18)
    assert (deltas['weak_clear_all_gained'], deltas['weak_clear_all_lost']) == (14, 6)
    assert (deltas['single_10_old'], deltas['single_10_new']) == (15, 30)
    assert summary['reference']['weak_clear'] == 94
    assert summary['reference']['single'] == 346
    assert summary['groups']['reference'] == 550
    assert summary['marine']['shape'] == summary['marine']['old'] == 0
    for key, targets in [('old', (59, 25, 9, 131)), ('point', (61, 29, 10, 131)),
                         ('amplitude', (92, 36, 10, 148)), ('guarded', (97, 50, 17, 165))]:
        stats = summary['methods'][key]
        assert stats['budget'] == 178 and stats['fallback'] == 0
        assert tuple(stats[k] for k in ('exact', 'single', 'weak_clear', 'combined')) == targets
    for row in rows:
        assert len(row['picks']['old']) == len(row['picks']['guarded'])
    # In particular replay the last (negative delta) day rather than cherry-pick a win.
    regenerated = replay.scene(paths, data.HOLDOUT[-1], replay.learn(paths), False)
    assert regenerated['methods'] == rows[-1]['methods']
    assert json.loads(json.dumps(regenerated['picks'])) == rows[-1]['picks']

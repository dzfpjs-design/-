"""Cost, spatial matching, and time leakage checks for offline fire residuals."""
import json
import os
from pathlib import Path

import pytest

from scripts import fire_residual_eval as replay
from scripts import fire_residual_signal as signal


def test_strict_matching_does_not_award_neighbors_and_counts_merges_once():
    assert replay.touched({(1, 1)}, {(2, 1)}) == set()
    assert len(replay.touched({(1, 1), (3, 1)}, {(1, 1), (2, 1), (3, 1)})) == 1


@pytest.mark.parametrize('hot,active,picks,fixed,expected', [
    (False, set(), set(), set(), 'no_same_cell_candidate'),
    (True, {(3, 3)}, set(), set(), 'near_primary'),
    (True, set(), {(1, 1)}, set(), 'near_another_pick'),
    (True, set(), set(), {(2, 2)}, 'historical_fixed_source'),
    (True, set(), {(8, 8)}, set(), 'budget'),
    (True, {(2, 2)}, set(), set(), 'merged'),
])
def test_each_missed_group_has_one_reason(hot, active, picks, fixed, expected):
    score = {(2, 2): {'prior': float(hot)}}
    assert replay.reason({(2, 2)}, active, picks, fixed, score) == expected


def test_fixed_thermal_source_main_alert_and_daylight_unchanged():
    scored = {(x, x): dict.fromkeys(replay.METHODS, value)
              for x, value in ((10, 4.), (14, 3.), (15, 2.), (20, 1.))}
    active = {(14, 14)}
    for night in (True, False):
        results = replay.queues(scored, active, [(9, 2)], {(10, 10)}, night=night)
        assert all(p == ([(20, 20)] if night else []) for p, _ in results.values())
        assert active == {(14, 14)}


def test_leave_entire_date_out_even_if_platform_differs():
    np = pytest.importorskip('numpy')
    base = np.ones((5, 5))
    days = {'01': (base, np.array([0., .25])), '02': (base, np.array([1., -1.]))}
    history = {'01': {(1, 2)}, '02': {(1, 2)}}
    _, offset, fixed = replay.model((days, history), '02')
    assert offset.tolist() == [0., .25]
    assert not fixed


def test_no_surrounding_heat_transient_or_uniform_cloud_as_local_signal():
    np = pytest.importorskip('numpy')
    x, y = signal.X0+10, signal.Y0+10
    cube = np.full((3, 2, 21, 21), 278., dtype=np.float32)
    cube[:, 0, 10:12, 9:11] += [[3., 5.], [3., 5.]]
    offset = signal.calibration(cube, {(x, y)})
    assert np.allclose(offset, [-.375, .5])
    kernel = signal.kernels(offset)['narrow']

    def scores(arr):
        return signal.score(arr, (x, x, y, y), kernel, offset)

    assert scores(cube)[x, y]['corrected'] > 0.
    for kind in ('adjacent', 'transient', 'uniform', 'missing'):
        test = cube.copy()
        if kind == 'adjacent':
            test[:, 0, 10, 10] = 278.
        elif kind == 'transient':
            test[:-1] = 278.
        elif kind == 'uniform':
            test[:, 0] = 284.
        else:
            test[-1, 0, 10, 10] = np.nan
        assert scores(test) == {}
    with pytest.raises(ValueError, match='没有'):
        signal.calibration(cube, set())


def test_history_never_uses_same_pass_or_future_information():
    from datetime import datetime, timedelta, timezone
    from scripts import fire_residual_history as history
    now = datetime(2020, 1, 4, 13, tzinfo=timezone.utc)
    index = {
        (1, 1): {(now-timedelta(hours=27), 'Terra', '0')},
        (2, 2): {(now-timedelta(hours=1), 'Aqua', '2'), (now-timedelta(hours=2), 'Terra', '2')},
        (3, 3): {(now-timedelta(hours=48), 'Terra', '2'), (now-timedelta(hours=25), 'N', '2')},
        (4, 4): {(now-timedelta(minutes=6), 'N', '0'), (now+timedelta(hours=3), 'N', '0')},
        (5, 5): {(now-timedelta(days=6), 'N', '0')},
    }
    assert history.preceding(index, now) == ({(1, 1)}, {(3, 3)})
    assert history.preceding(index, now, exclude='Terra') == (set(), set())
    assert history.preceding(index, now, lag=1/3) == ({(1, 1)}, {(2, 2), (3, 3)})
    with pytest.raises(ValueError):
        history.preceding(index, now, lag=0)


def test_history_cannot_request_a_review_without_current_signal():
    from scripts import fire_residual_history as history
    prior = [(k, k) for k in (3, 6, 9, 12)]
    pool = {p: (1., 1., 7) for p in prior}
    pool[(28, 28)] = (0., 3., 5)
    pool[(32, 32)] = (0., 1., 6)
    assert history.fuse(pool, prior, set(), set(), {(28, 28)}) == prior
    assert history.fuse(pool, prior, set(), set(), {(32, 32)}, sustained=True) == prior
    assert history.fuse(pool, prior, set(), set(), {(32, 32)}) == [*prior[:3], (32, 32)]


def test_real_replay_residuals_and_an_unfavorable_date():
    """Provide R:N:M:C:W from the offline evaluation for replay."""
    from scripts import fire_residual_audit as audit
    if not os.environ.get('GA_FIRE_RESIDUAL'):
        pytest.skip('需要库外封存资料')
    out, *paths = map(Path, os.environ['GA_FIRE_RESIDUAL'].split(os.pathsep))
    assert len(paths) == 4
    specs = replay.data.HOLDOUT
    rows = [json.loads((out/'later'/f'{s[0]}.review.json').read_text()) for s in specs]
    trace = [json.loads((out/'audit-later'/f'{s[0]}.review.json').read_text()) for s in specs]
    totals = replay.aggregate(rows)
    assert totals == json.loads((out/'later'/'totals.json').read_text())
    assert totals['ceiling'] == 250 and totals['primary'] == 72
    counts = totals['detail']['all']
    assert counts['references'] == 550
    assert counts['old'] == counts['new'] == 165
    assert counts['lost'] == counts['gained'] == 28
    assert sum(counts['causes'].values()) == 385
    assert counts['causes']['no_same_cell_candidate'] == 168
    second = audit.aggregate(trace)
    assert second == json.loads((out/'audit-later'/'totals.json').read_text())
    assert all(m['budget'] == 178 for m in second['methods'].values())
    assert sum(v for key, v in second['diagnoses']['all'].items() if key != 'nearby_only') == 168
    assert replay.sample(paths, replay.DAY, None)['added'] == 0
    # Replay one regression. The old queue must match every previously frozen coordinate.
    date = next(s for s in specs if s[0] == '2020-01-13')
    trial = replay.sample(paths, date, replay.train(paths))
    assert trial['methods'] == rows[specs.index(date)]['methods']
    assert trial['methods']['corrected']['groups'] < trial['methods']['prior']['groups']

"""Tests for a strictly offline, fixed-budget repeat-scan experiment."""
from datetime import datetime, timezone, timedelta
import json
import os
from pathlib import Path

import pytest

from scripts import fire_lagthermal_eval as replay
from scripts import fire_lagthermal_signal as signal


def test_current_and_previous_must_both_support_a_weak_detection():
    np = pytest.importorskip('numpy')
    z = np.full((2, 3, 8), 2.9)
    center = np.full_like(z, 1.1)
    z[0, -1, 1] = 1.9
    z[1, :-1, 2] = 1.9
    center[:, -1, 3] = 1
    z[:, :, 4] = 3.5  # Already handled by the original detector.
    z[0, 0, 5] = np.nan
    center[0, 1, 6] = np.inf
    z[:, 0, 7] = 50
    z[:, 1:, 7] = 2.01  # An arbitrarily hot past sample cannot dominate.
    ok, _ = signal.support(z, center, np.full((2, 3), .75))
    assert ok.tolist() == [True, False, False, False, False, False, False, False]


def test_identical_scans_have_no_independence_bonus():
    np = pytest.importorskip('numpy')
    z = np.full((2, 3, 1), 2.8)
    assert signal.support(z, z, np.zeros((2, 3)))[0].item()
    ok, pooled = signal.support(z, z, np.ones((2, 3)))
    assert not ok.item() and pooled.item() == pytest.approx(2.8)
    assert signal.denominators(np.full((2, 3), -.3)) == pytest.approx([3**.5]*2)


@pytest.mark.parametrize('value', [float('nan'), float('inf'), 1.2, -1.01])
def test_invalid_calibration_fails_closed(value):
    np = pytest.importorskip('numpy')
    with pytest.raises(ValueError):
        signal.denominators(np.full((2, 3), value))


def test_background_must_be_complete_and_nonconstant():
    np = pytest.importorskip('numpy')
    empty = np.full((3, 2, *replay.data.SHAPE), np.nan, dtype='f4')
    with pytest.raises(ValueError, match='insufficient'):
        signal.sample_background(empty)
    with pytest.raises(ValueError, match='variance'):
        signal.daily_correlations(np.zeros((2, 3, 1024, 25)), np.eye(5))


def test_missing_window_or_impossible_temperature_never_produces_a_nomination():
    np = pytest.importorskip('numpy')
    grid = np.full((3, 2, *replay.data.SHAPE), 290., dtype='f4')
    grid[:, 0, 10, 10] += 5
    kernel = np.zeros((5, 5))
    kernel[2, 2] = 1.
    args = ((2980, 2980, 4411, 4411), kernel, np.zeros((2, 3)))
    assert signal.inspect(grid, *args)[0][(2980, 4411)]['prior'] > 0
    for value in (np.nan, np.inf, 50., 501.):
        grid[0, 0, 11, 11] = value
        assert signal.inspect(grid, *args) == ({}, {})
    with pytest.raises(ValueError):
        signal.inspect(grid[:2], *args)
    with pytest.raises(ValueError):
        signal.inspect(grid, args[0], kernel * 0, args[2])


def test_tail_respects_budget_neighbors_fixed_and_daylight():
    queue = [(x, 1) for x in range(0, 24, 3)]
    scores = {p: dict(pooled=s, current=2.6) for p, s in
              [((0, 2), 7), ((3, 9), 6), ((8, 6), 5), ((4, 6), 4),
               ((5, 6), 3.9), ((15, 8), 3.8), ((17, 6), 3.7)]}
    args = (queue, scores, {(2, 8)}, {(8, 6)})
    assert signal.replace_tail(*args, night=True) == queue[:6] + [(4, 6), (15, 8)]
    assert signal.replace_tail(*args, night=False) == []
    assert signal.replace_tail(queue[:3], *args[1:], night=True) == queue[:3]
    assert signal.replace_tail(queue, {}, set(), set(), night=True) == queue
    with pytest.raises(ValueError):
        signal.replace_tail(queue, scores, {queue[0]}, set(), night=True)


def test_reject_missing_out_of_order_and_off_date_data():
    spec = replay.data.HOLDOUT[0]
    slots = spec[2]
    scans = {}
    for slot in slots:
        t = datetime.strptime(spec[0] + slot, '%Y-%m-%d%H%M').replace(tzinfo=timezone.utc)
        scans[slot] = ({y: (t, t) for y in range(4411, 4701)}, {})
    replay.validate(scans, spec)
    with pytest.raises(ValueError):
        replay.validate(dict(reversed(scans.items())), spec)
    for pair in ((t, None), (t, t+timedelta(days=1)), (t, t.replace(tzinfo=None))):
        scans[slots[-1]][0][4411] = pair
        with pytest.raises(ValueError, match='timestamp'):
            replay.validate(scans, spec)


def test_calibration_excludes_target_date_and_unregistered_dates(monkeypatch):
    np = pytest.importorskip('numpy')
    dates = sorted(s[0] for s in replay.data.DEV)
    kernel = np.eye(5)
    training = {d: (kernel, i, set()) for i, d in enumerate(dates)}
    calls = []

    def observe(samples, _):
        calls.append(samples)
        return np.zeros((2, 3))

    monkeypatch.setattr(signal, 'daily_correlations', observe)
    assert replay.model(training, dates[2])[-1] == dates[:2] + dates[3:]
    assert calls == [0, 1, 3, 4, 5, 6]
    training[replay.data.HOLDOUT[0][0]] = (kernel, 77, set())
    with pytest.raises(ValueError):
        replay.model(training, dates[2])


@pytest.mark.skipif(not os.getenv('GA_FIRE_LAGTHERMAL'), reason='private archive not mounted')
def test_private_replay_and_per_date_ledger():
    root = Path(os.environ['GA_FIRE_LAGTHERMAL'])
    paths = [root / name for name in ('邻域评估', '交叉核验', '云量与对照', '弱热源实测')]
    folder = root/'时序噪声'/'later'
    rows = [json.loads((folder/f'{s[0]}.json').read_text()) for s in replay.data.HOLDOUT]
    totals = replay.total(rows)
    assert totals == json.loads((folder/'totals.json').read_text())
    assert totals['counts']['missed_candidates'] == 168
    assert totals['counts']['references'] == 550
    assert totals['counts']['sea'] == 13690
    for r in rows:
        a, b = r['metrics']['prior'], r['metrics']['pooled']
        assert a['budget'] == b['budget'] >= r['counts']['replaced'] * 4
        assert b['groups'] - a['groups'] == r['counts']['gained'] - r['counts']['lost']
    assert totals['metrics']['prior']['groups'] == 165
    assert totals['metrics']['pooled']['groups'] == 159
    actual = replay.scene(paths, replay.data.HOLDOUT[1], replay.train(paths))
    assert json.loads(json.dumps(actual, allow_nan=False)) == rows[1]

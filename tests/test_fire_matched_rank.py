"""Synthetic native-grid checks, without any event coordinates or labels."""
import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest import TestCase

from generic_agents.fire_thermal import ThermalSample
from scripts.fire_matched_rank import rank


ANCHOR = (2980, 2030)
EDGE = (2985, 2026)
FIRST = (2975, 2025)
EMPTY = dict(pixel=None, score=None, valid=0)


def frame(day=0, changes=None, shift=0, seconds=0):
    stamp = datetime(2025, 6, 16, 3, tzinfo=timezone.utc) - timedelta(days=day, seconds=seconds)
    x, y = ANCHOR
    grid = {(x+i, y+j): (290.+shift, 288.+shift)
            for i in range(-10, 11) for j in range(-10, 11)}
    grid.update(changes or {})
    return ThermalSample('Himawari-9', ANCHOR, stamp, stamp, 13., 145., 1500., grid)


class MatchedRankTests(TestCase):
    def test_fixed_heat_and_common_drift_do_not_beat_new_weekly_rise(self):
        history = [frame(i, {ANCHOR: (310.+i, 288.+i)}, shift=i) for i in range(1, 5)]
        current = frame(changes={ANCHOR: (310., 288.), EDGE: (296., 289.),
                                 (2986, 2030): (360., 288.)})
        before = current.grid.copy()
        result = rank(current, history)
        self.assertEqual(result['spatial'], dict(pixel=list(ANCHOR), score=20., valid=121))
        self.assertEqual(result['weekly'], dict(pixel=list(EDGE), score=5., valid=121))
        self.assertEqual(result, rank(current, reversed(history)))
        self.assertEqual(current.grid, before)
        self.assertEqual(json.loads(json.dumps(result, allow_nan=False)), result)

    def test_temporal_mad_and_outlier(self):
        history = [frame(i, {EDGE: (290.+rise, 288.)})
                   for i, rise in enumerate((0, 2, 4, 6, 40), 1)]
        current = frame(changes={EDGE: (300., 288.)})
        self.assertAlmostEqual(rank(current, history)['weekly']['score'], 6 / (2*1.4826))

    def test_uniform_scene_uses_scan_order_and_no_detection_threshold(self):
        current = replace(frame(), grid=dict(reversed(frame().grid.items())))
        self.assertEqual(rank(current, []), dict(
            spatial=dict(pixel=list(FIRST), score=0., valid=121), weekly=EMPTY))

    def test_neither_warm_surface_nor_band_gap_alone_is_a_joint_rise(self):
        current = frame(changes={FIRST: (300., 298.), ANCHOR: (290., 285.),
                                 EDGE: (290.25, 288.)})
        self.assertEqual(rank(current, [])['spatial'],
                         dict(pixel=list(EDGE), score=.25, valid=121))

    def test_count_per_pixel_with_cloud_water_and_invalid_values(self):
        current = frame(changes={EDGE: (294., 288.), FIRST: (310., 260.),
                                 (2976, 2025): (float('nan'), 288.), (2977, 2025): None,
                                 (2978, 2025): (235., 235.)})
        history = [frame(i) for i in (1, 2, 3)]
        history.append(replace(frame(7, {EDGE: (298., 270.)}), cloud_masked=True))
        result = rank(current, history)
        self.assertEqual(result['spatial'], dict(pixel=list(EDGE), score=4., valid=117))
        self.assertEqual(result['weekly'], dict(pixel=[2979, 2025], score=0., valid=115))
        self.assertEqual(rank(replace(current, water_masked=True), [])['spatial']['valid'], 116)

    def test_four_distinct_matching_days_are_required(self):
        current = frame()
        days = [frame(i) for i in (1, 3, 5)]
        for bad in (days[0], frame(8), frame(-1), current, frame(2, seconds=61),
                    replace(frame(2), observed13_at=None),
                    replace(frame(2), observed13_at=frame(2, seconds=61).observed_at),
                    replace(frame(2), satellite='Himawari-8'), replace(frame(2), pixel=EDGE),
                    replace(frame(2), longitude=146.)):
            self.assertEqual(rank(current, days + [bad])['weekly'], EMPTY)
        days.extend([frame(2), frame(2, {ANCHOR: (310., 288.)})])
        self.assertEqual(rank(current, days)['weekly'], EMPTY)
        self.assertEqual(rank(current, days + [frame(7, seconds=60)])['weekly']['valid'], 121)

    def test_same_utc_does_not_mix_twilight_into_daytime_history(self):
        def sunrise(day):
            stamp = datetime(2025, 3, 21, 21, 30, tzinfo=timezone.utc) - timedelta(days=day)
            return replace(frame(), latitude=42., observed_at=stamp, observed13_at=stamp)
        history = [sunrise(i) for i in (1, 2, 3, 7)]
        self.assertEqual(rank(sunrise(0), history)['weekly'], EMPTY)
        self.assertEqual(rank(sunrise(0), history + [sunrise(4)])['weekly']['valid'], 121)

    def test_missing_background_and_invalid_clock_return_no_scores(self):
        current = frame()
        for bad in (replace(current, grid={ANCHOR: (350., 288.)}),
                    replace(current, observed13_at=None),
                    replace(current, observed13_at=frame(seconds=61).observed_at)):
            self.assertEqual(rank(bad, []), dict(spatial=EMPTY, weekly=EMPTY))

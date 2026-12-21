"""Safety of the offline PTZ / weather control sampling and comparison."""
from collections import Counter
from datetime import datetime, timedelta
from hashlib import sha256
import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import patch

if importlib.util.find_spec('cv2') is not None:
    from scripts import fire_shift_controls as trial
else:
    trial = None


def sequence(stamps, poses):
    out = []
    for i, (cs, pose) in enumerate(zip(stamps, poses, strict=True)):
        stamp = datetime(2016, 1, 1) + timedelta(milliseconds=10*cs)
        out.append((i+10, (stamp.isoformat(), pose) if pose else None, str(i)))
    return out


EAST, WEST, ZOOM = '+90.0/-1/1', '-90.0/-1/1', '-90.0/-1/2'


@skipUnless(trial is not None, 'Needs the vision runtime')
class ShiftControlTest(TestCase):
    def test_adjacent_camera_clock_and_settled_zoom_bracket(self):
        rows = sequence([0, 99, 199, 399, 600, 1200], [EAST, EAST, WEST, ZOOM, ZOOM, ZOOM])
        excluded = Counter()
        pairs = list(trial.project_pairs('a', rows, excluded))
        self.assertFalse(excluded)
        self.assertEqual([p[1:3] for p in pairs if p[0] == 'adjacent'], [
            ('fixed', 'under1s'), ('pan', '1to2s'), ('zoom', '1to2s'),
            ('fixed', 'over2to6s'), ('fixed', 'over2to6s')])
        self.assertEqual([p for p in pairs if p[0] == 'settled'],
                         [('settled', 'zoom', 'bracket', 'a', 10, 'a', 14, 600)])

    def test_repeated_clocks_gaps_missing_and_identical_frames_break_continuity(self):
        rows = sequence([0, 100, 100, 200, 300, 901, 1000, 1100],
                        [EAST, EAST, EAST, WEST, WEST, WEST, None, WEST])
        rows[4] = (*rows[4][:2], rows[3][2])
        excluded = Counter()
        self.assertEqual(list(trial.project_pairs('a', rows, excluded)), [])
        self.assertEqual(excluded, {'nonunique_clock': 3, 'same_file': 1,
                                    'clock_gap': 1, 'missing_clock': 2})

    def test_return_to_same_pose_and_interrupted_sweep_are_not_settled_negatives(self):
        for poses in ([EAST, EAST, WEST, EAST, EAST],
                      [EAST, EAST, WEST, None, WEST, WEST]):
            rows = sequence(range(0, 100*len(poses), 100), poses)
            pairs = list(trial.project_pairs('a', rows, Counter()))
            self.assertTrue(all(p[0] == 'adjacent' for p in pairs))

    def test_wrong_bearings_are_same_weather_and_station_only(self):
        clips = [("a", "site1", "east", "fog"), ("b", "site1", "west", "fog"),
                 ("c", "site1", "east", "clear"), ("d", "site2", "west", "fog")]
        pairs = list(trial.different_directions(clips))
        self.assertEqual(len(pairs), 8)
        self.assertEqual({(p[3], p[5]) for p in pairs}, {('a', 'b'), ('b', 'a')})
        self.assertTrue(all(p[4] == p[6] and p[7] is None for p in pairs))

    def test_file_substitution_rejected_before_decoding(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve()
            path = folder/'frame.jpg'
            path.write_bytes(b'second')
            with patch.object(trial.cv2, 'imdecode') as decode:
                with self.assertRaisesRegex(ValueError, 'Unverified image'):
                    trial.read_view('arbitrary', 2, (path, sha256(b'first').hexdigest()))
                decode.assert_not_called()

    def test_comparison_excludes_repeats_and_both_methods_see_same_photos(self):
        a = (SimpleNamespace(pixels_sha256=b'a'), 'now')
        b = (SimpleNamespace(pixels_sha256=b'b'), 'prior')
        with patch.object(trial.fixed, 'same_background', return_value=False) as old, \
                patch.object(trial.candidate, 'estimate',
                             return_value=SimpleNamespace(dx=1, dy=-2)) as new:
            self.assertIsNone(trial.compare(a, a))
            self.assertEqual(trial.compare(a, b), (False, [1., -2.]))
            old.assert_called_once_with(a[0], b[0])
            new.assert_called_once_with('now', 'prior')

    def test_added_is_disjoint_and_incomplete_predictions_fail(self):
        pairs = [('weather', 'fog', 'index', 'a', i, 'a', i+1, None) for i in range(5)]
        plan = dict(pairs=pairs, excluded={})
        results = dict(plan='p', observations=[None, [False, [0, 1]], [True, [0, 0]],
                                               [True, None], [False, None]])
        summary = trial.summarize(plan, 'p', results)
        self.assertEqual(summary['groups']['weather.fog.index'],
                         dict(skipped_duplicate=1, valid=4, old=2, estimate=2, both=1,
                              added=1, union=3))
        with self.assertRaises(ValueError):
            trial.summarize(plan, 'another', results)
        results['observations'].pop()
        with self.assertRaises(ValueError):
            trial.summarize(plan, 'p', results)

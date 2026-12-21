"""Verify temporal and spatial evidence limits without a detector or camera connection."""
from importlib.util import find_spec
from unittest import TestCase, main, skipUnless
from unittest.mock import patch

VISION = all(find_spec(name) is not None for name in ('cv2', 'numpy'))
if VISION:
    import numpy as np
    from scripts import fire_watch_growth as growth


@skipUnless(VISION, 'Requires the local vision runtime')
class Continuity(TestCase):
    def setUp(self):
        self.cam = growth.Camera()
        self.frame = np.random.default_rng(89).integers(20, 230, (180, 320, 3), dtype=np.uint8)

    def add(self, ms, level, scope='cam/pose/grant'):
        shot = self.frame.copy()
        shot[50:66, 90:102] = level
        return self.cam.add(scope, ms, shot)

    def assert_clean(self):
        self.assertFalse(self.cam.history or self.cam.photos)
        self.assertIsNone(self.cam.anchor)
        self.assertIsNone(self.cam.last)
        self.assertIsNone(self.cam.at)
        self.assertIsNone(self.cam.scope)
        for lane in self.cam.lanes.values():
            self.assertFalse(lane.scores or lane.tracks)

    def assert_first(self, result, reason, ms):
        self.assertEqual(result, dict(reset=reason, short=dict(state='warming'), long=dict(state='warming')))
        self.assertEqual([v[0] for v in self.cam.history], [ms])
        self.assertEqual([v[0] for v in self.cam.photos], [ms])
        self.assertIs(self.cam.last, self.cam.anchor)

    def test_bad_scope_or_clock_discards_prior_state(self):
        for scope, ms in [(None,1000), (' ',1000), (3,1000), ('a',-1), ('a',1.1), ('a',True)]:
            with self.subTest(scope=scope, ms=ms):
                self.add(0, 2)
                with self.assertRaises(ValueError):
                    self.add(ms, 3, scope)
                self.assert_clean()

    def test_scope_rate_and_gap_boundaries(self):
        self.assert_first(self.add(0, 1), 'source', 0)
        self.assertEqual(self.add(999, 2), dict(skipped='rate'))
        self.assertNotIn('reset', self.add(1000, 2))
        self.assertNotIn('reset', self.add(7000, 3))
        self.assertEqual([v[0] for v in self.cam.photos], [7000])
        self.assert_first(self.add(13001, 4), 'gap', 13001)
        self.assert_first(self.add(0, 4, 'another/grant'), 'source', 0)

    def test_stale_clock_and_identical_pixels_break_support(self):
        for ms, reason in ((1000,'clock'), (500,'clock'), (2000,'duplicate')):
            with self.subTest(ms=ms):
                self.add(1000, 10)
                self.assertEqual(self.add(ms, 10), dict(reset=reason))
                self.assert_clean()

    def test_view_must_match_both_predecessor_and_anchor(self):
        self.add(0, 1)
        self.add(1000, 2)
        with patch.object(growth, 'same_background', side_effect=[True,False]):
            self.assert_first(self.add(2000, 3), 'view', 2000)
        with patch.object(growth, 'same_background', return_value=False):
            self.assert_first(self.add(3000, 4), 'view', 3000)

    def test_error_while_scoring_cannot_leave_a_reference(self):
        for i in range(3):
            self.add(i*4000, i)
        with patch.object(growth, 'field', side_effect=RuntimeError('frame unavailable')):
            with self.assertRaises(RuntimeError):
                self.add(12000, 4)
        self.assert_clean()
        self.assert_first(self.add(16000, 5), 'source', 16000)


@skipUnless(VISION, 'Requires the local vision runtime')
class Growth(TestCase):
    def setUp(self):
        self.search = growth.Search(12000)

    @staticmethod
    def score(top, other=0., x=80):
        arr = np.zeros((180,320), dtype=np.float32)
        arr[60,x], arr[90,190] = top, other
        return arr

    def run_series(self, scores, times=(12000,16000,20000,22000,24000)):
        self.search.clear()
        with patch.object(growth, 'field', side_effect=scores):
            return [self.search.inspect(t, None, [(t-12000,None)]) for t in times]

    def test_reference_tie_uses_earlier_frame_and_never_future(self):
        refs = [(9000,'newer'), (7000,'older'), (20000,'now'), (25000,'future')]
        with patch.object(growth, 'field', return_value=self.score(8)) as evaluate:
            self.assertEqual(self.search.inspect(20000, 'image', refs), dict(state='warming'))
            evaluate.assert_called_once_with('older', 'image')
            for t in (20000, 25000, 11001, 4999):
                self.assertEqual(self.search.inspect(20000, 'image', [(t,'bad')]), dict(state='warming'))
                self.assertFalse(self.search.scores or self.search.tracks)
            self.assertEqual(evaluate.call_count, 1)
        with self.assertRaises(ValueError):
            growth.Search(7000)

    def test_score_span_and_three_consistent_locations_are_all_required(self):
        responses = self.run_series([self.score(5)]*5)
        self.assertEqual([r['state'] for r in responses],
                         ['warming','warming','searched','searched','located'])
        self.assertFalse(any('box' in r for r in responses[:-1]))
        self.assertEqual(responses[-1]['box'], [138/640,107/360,182/640,133/360])
        early = self.run_series([self.score(8)]*6, (12000,16000,19999,20000,22000,23999))
        self.assertEqual(early[2]['state'], 'warming')
        self.assertNotIn('box', early[-1])

    def test_competing_peak_floor_and_current_support(self):
        for value, other, state in ((4.99,0,'searched'), (13,10,'located'), (12.99,10,'searched')):
            seq = self.run_series([self.score(value,other)]*5)
            self.assertEqual(seq[-1]['state'], state)
        disappeared = self.run_series([self.score(12)]*4 + [self.score(0)])
        self.assertEqual(disappeared[-1]['state'], 'searched')
        self.assertFalse(self.search.tracks)

    def test_gap_or_displaced_peak_restarts_tracking(self):
        seq = self.run_series([self.score(8)]*5, (12000,16000,20000,22000,28001))
        self.assertEqual(seq[-1], dict(state='warming'))
        self.assertFalse(self.search.tracks)
        for offset, expected in ((4,'located'), (5,'searched')):
            seq = self.run_series([self.score(8)]*4 + [self.score(60,x=80+offset)])
            self.assertEqual(seq[-1]['state'], expected)

    def test_edge_and_recorder_strip_are_excluded(self):
        previous = np.zeros((360,640), dtype=np.float32)
        current = previous.copy()
        for y,x in ((14,300), (74,16), (340,300), (74,620), (100,320)):
            current[y-5:y+6,x-5:x+6] = 40
        y,x = np.indices(previous.shape, dtype=np.float32)
        flow = -np.stack((x,y),axis=-1)*.01
        with patch.object(growth.cv2, 'calcOpticalFlowFarneback', return_value=flow):
            values = growth.field(previous, current)
        self.assertGreater(values[50,160], 0)
        self.assertFalse(values[:10].any() or values[-17:].any())
        self.assertFalse(values[:,:12].any() or values[:,-12:].any())
        self.assertIsNone(growth.peak(growth.field(current, current)))


if __name__ == '__main__':
    main()

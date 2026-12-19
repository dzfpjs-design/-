"""Offline head-order tests run with the same Python as local inference."""
from importlib.util import find_spec
import unittest


@unittest.skipUnless(find_spec('numpy') and find_spec('cv2'), 'Use the detector environment')
class ProposalOrderTests(unittest.TestCase):
    def setUp(self):
        import numpy as np
        from scripts import fire_proposal_order as study
        self.study = study
        self.truth = np.array([[.55, .5, .7, .68]])
        self.pool = np.tile([.1, .15, .22, .25, .10], (2, study.LIMIT, 1))
        self.pool[0, 0, 4] = .45
        self.pool[1, 0, :4] = self.truth[0]
        self.pool[1, 0, 4] = .40

    def test_rank_does_not_admit_a_photo_below_the_reference_floor(self):
        key = {'edition':'1.0'}
        fitted, weights = self.study.fit([(key, self.pool, self.truth)])
        self.assertEqual(fitted, 1)
        result = self.study.choose(self.pool, self.pool[:, 0], weights)
        self.assertIsNone(result['current'])
        self.assertEqual(result['ranked'], self.truth[0].tolist())
        counts = self.study.tally([(result, self.truth.tolist())])
        self.assertEqual((counts['photos'], counts.get('offered',0), counts['ranked']), (1,0,1))

    def test_different_edition_unreachable_truth_and_corrupt_order_rejected(self):
        with self.assertRaises(ValueError):
            self.study.fit([({'edition':'2.0'}, self.pool, self.truth)])
        with self.assertRaises(ValueError):
            self.study.fit([({'edition':'1.0'}, self.pool, self.truth+.2)])
        self.pool[0,-1,4] = .9
        with self.assertRaises(ValueError):
            self.study.features(self.pool)

    def test_net_gain_never_hides_the_number_of_boxes_lost(self):
        good = self.truth[0].tolist()
        bad = self.pool[0, 0, :4].tolist()
        a = dict(primary=bad, secondary=good, current=good, ranked=bad)
        b = dict(a, current=bad, ranked=good)
        counts = self.study.tally([(row, [good]) for row in (a,b)])
        self.assertEqual((counts['current'], counts['ranked_if_offered']), (1,1))
        self.assertEqual((counts['new'], counts['lost']), (1,1))

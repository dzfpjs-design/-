"""Offline local-transmission checks. No detector weights, files or database required."""
from importlib.util import find_spec
from unittest import TestCase, skipUnless

VISION = all(find_spec(name) for name in ('cv2', 'numpy'))
if VISION:
    import cv2
    import numpy as np
    from scripts import fire_transmission as tx


@skipUnless(VISION, 'Requires a local CPU vision environment')
class Transmission(TestCase):
    def test_rejects_mixed_stale_and_duplicate_sources(self):
        row = dict(group='g', site='s', stamp=600, size=[1920, 1080], digest='current')
        refs = [dict(row, stamp=600-delta, digest=str(delta)) for delta in (60, 180, 330)]
        tx.check_history(row, refs)
        for patch in (dict(site='other'), dict(group='other'), dict(size=[30, 20]),
                      dict(digest='current'), dict(digest='330'), dict(stamp=601),
                      dict(stamp=400)):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                tx.check_history(row, [dict(refs[0], **patch), *refs[1:]])

    def test_full_frame_recovers_both_dark_and_bright_local_mixtures(self):
        previous = cv2.getNumThreads()
        cv2.setNumThreads(1)
        self.addCleanup(cv2.setNumThreads, previous)
        textured = np.random.default_rng(23).integers(45, 190, (tx.H, tx.W), np.uint8)
        chroma = np.zeros_like(textured, dtype=np.float32)
        expected = (320, 220, 356, 244)
        for light in (10, 230):
            current = textured.copy()
            crop = current[220:244, 320:356]
            crop[:] = np.rint(.55*crop + .45*light)
            field = tx.moments((current, chroma), (textured, chroma))
            windows = tx.peaks(field)
            self.assertTrue(windows)
            check = tx.local(field, windows)
            found = tx.rank(windows, [check, check, check])
            self.assertTrue(found)
            normalized = [q/n for q, n in zip(expected, [tx.W, tx.H, tx.W, tx.H])]
            self.assertGreaterEqual(tx.iou(found[0]['box'], normalized), .5)
            self.assertAlmostEqual(found[0]['attenuation'][0], .45, delta=.08)

    def test_no_proposal_for_global_gain_or_flat_background(self):
        x = np.arange(32, 132, dtype=np.float32)
        def stats(before, after):
            return np.array([[before.mean(), after.mean(), (before**2).mean(),
                              (after**2).mean(), (before*after).mean(), 0, 0]])
        ring = stats(x, .6*x+32)
        uniform = stats(x*0+87, x*0+138)
        for center in (ring, uniform):
            score, _, _ = tx.evidence(center, ring)
            self.assertEqual(score.tolist(), [0.])

    def test_requires_consistent_change_across_references(self):
        def item(score, direction):
            return tuple(np.array([value], dtype=float) for value in (score, direction, .4))
        a, b, empty = item(2, 20), item(3, -20), item(0, 0)
        boxes = [(2, 2, 8, 8)]
        self.assertEqual(tx.rank(boxes, [a, a, b]), [])
        self.assertEqual(tx.rank(boxes, [b, b, empty]), [])
        self.assertEqual(len(tx.rank(boxes, [a, empty, a])), 1)

    def test_control_gate_counts_groups_and_preserves_unaligned_cases(self):
        correct = dict(box=[.2, .2, .5, .5], score=.45)
        wrong = dict(box=[.6, .6, .7, .7], score=.8)
        cases = []
        for group, key, boxes in [('a', 'a1', [wrong, correct]), ('a', 'a2', [wrong]), ('b', 'b', [])]:
            cases += [dict(group=group, key=key, pair=key, boxes=[correct['box']],
                           candidates=boxes, status='ok' if boxes else 'unstable'),
                      dict(group=group, key=key+'n', pair=key, boxes=[],
                           candidates=[wrong] if key == 'a1' else [], status='ok')]
        report = tx.evaluate(cases, .9)
        self.assertEqual((report['groups'], report['pairs'], report['unaligned']), (2, 3, 1))
        self.assertEqual(report['top1']['hits'], 0)
        self.assertEqual(report['top5']['hits'], 1)
        self.assertEqual(report['top5']['hit_without_control'], 0)
        self.assertEqual(report['top5']['control_frames'], 1)
        self.assertEqual(report['review']['proposed'], 0)
        with self.assertRaises(ValueError):
            tx.evaluate(cases[:-1], .9)

"""Synthetic-only checks for the offline peak and neighboring-cell experiment."""

import math
import unittest

try:
    import torch
    from scripts.fire_micro_peaks import decode
    from scripts.fire_pair_model import best
except ModuleNotFoundError as exc:
    if exc.name not in ('torch', 'numpy', 'cv2'):
        raise
    raise unittest.SkipTest('Requires the offline training environment') from exc


def output(height=9, width=15):
    x = torch.zeros(1, 5, height, width)
    x[:, 0] = -8.0
    return x


def support(x, row, col, cx, cy, scale=1.0):
    # cx and cy are absolute centers in grid coordinates, including half-cell offsets.
    x[0, 1:, row, col] = torch.tensor(
        [cx - col - 0.5, cy - row - 0.5, math.log(scale), math.log(scale)]
    )


class MicroPeaks(unittest.TestCase):
    def test_plain_matches_existing_decoder_and_no_inplace_changes(self):
        x = torch.randn(5, 17, 29, 5, generator=torch.Generator().manual_seed(3))
        x = x.permute(0, 3, 1, 2).requires_grad_()
        before = x.detach().clone()
        rows = decode(x)
        self.assertEqual([r['plain'] for r in rows], list(best(x)))
        self.assertTrue(torch.equal(x.detach(), before))
        for row in rows:
            self.assertEqual(set(row), {'plain', 'voted', 'peaks'})
            self.assertEqual(row['peaks'][0], row['plain'])
            self.assertEqual(row['voted']['score'], row['plain']['score'])
            self.assertEqual(len(row['peaks']), 20)
            scores = [p['score'] for p in row['peaks']]
            self.assertEqual(scores, sorted(scores, reverse=True))

    def test_project_before_clamping_and_do_not_vote_for_another_peak(self):
        x = output()
        x[0, 0, 4, 7] = 8
        x[0, 0, 4, 12] = 7
        support(x, 4, 7, 7.25, 4.625)
        for y, col in ((3, 6), (4, 6), (3, 7), (5, 8)):
            support(x, y, col, 7.75, 4.375)
        # A dissenting high-score neighbor must not shift the winning cell.
        x[0, 0, 4, 8] = 7.9
        support(x, 4, 8, 10.5, 4.5)
        row, = decode(x)
        self.assertNotEqual(row['voted'], row['plain'])
        target = x.clone()
        support(target, 4, 7, 7.75, 4.375)
        self.assertEqual(row['voted'], next(best(target)))
        self.assertEqual(len(row['peaks']), 2)
        x[0, 0, 4, 7:9] = -8
        self.assertEqual(row['peaks'][1], next(best(x)))

    def test_abstain_if_support_is_isolated_ambiguous_or_wrong_scale(self):
        for extra in (None, (7.9, 4.9, 1), (7.1, 4.1, 4)):
            x = output()
            x[0, 0, 4, 7] = 8
            support(x, 3, 7, 7.1, 4.1)
            if extra:
                support(x, 5, 7, *extra)
            row, = decode(x)
            self.assertEqual(row['plain'], row['voted'])

    def test_edge_keeps_valid_neighbors_and_never_wraps(self):
        x = output()
        x[0, 0, 0, 0] = 7
        for y, col in ((0, -1), (-1, 0)):
            support(x, y, col, 0.25, 0.5)
        row, = decode(x)
        self.assertEqual(row['voted'], row['plain'])
        for y, col in ((0, 1), (1, 0)):
            support(x, y, col, 0.25, 0.5)
        row, = decode(x)
        self.assertEqual(row['voted']['box'][:2], [0.0, 0.0])
        self.assertAlmostEqual(row['voted']['box'][2], 3.25 / 15)

    def test_plateau_ties_suppression_and_limit(self):
        x = output(20, 31)
        x[0, 0, ::3, ::3] = 3
        x[0, 0, 1, 1] = 3
        row, = decode(x)
        self.assertEqual(len(row['peaks']), 20)
        self.assertEqual(row['peaks'][0], next(best(x)))
        self.assertAlmostEqual(row['peaks'][1]['box'][2], 6.5 / 31)
        y = output(1, 9)
        y[0, 0, 0] = torch.tensor([4, 4, 4, 5, 1, 4, 4, 4, 4])
        row, = decode(y)
        self.assertEqual(len(row['peaks']), 2)
        self.assertEqual(row['peaks'][1]['box'][0], 5.5 / 9 - 3 / 9)
        self.assertEqual(len(decode(output())[0]['peaks']), 1)

    def test_huge_finite_values_and_singletons(self):
        x = output(1, 1).repeat(2, 1, 1, 1)
        x[0].fill_(torch.finfo(torch.float32).max)
        x[1].fill_(torch.finfo(torch.float32).min)
        for row, expected in zip(decode(x), best(x), strict=True):
            self.assertEqual(row['plain'], expected)
            self.assertEqual(row['peaks'], [expected])
            self.assertEqual(row['voted'], expected)
            self.assertTrue(all(0 <= c <= 1 for c in expected['box']))
        x = output(5, 11)
        x[0, 0, 0, 0] = 100
        x[0, 0, 4, 10] = 101
        self.assertEqual(decode(x)[0]['peaks'][0], next(best(x)))

    def test_invalid_shape_or_hidden_nonfinite(self):
        for value in (None, output().long(), output()[0], torch.zeros(1, 4, 7, 7), output(0, 4)):
            with self.assertRaises(ValueError):
                decode(value)
        for invalid in (float('nan'), math.inf, -math.inf):
            x = output()
            x[0, 0, 0, 0] = 1
            x[0, 4, -1, -1] = invalid
            with self.assertRaises(ValueError):
                decode(x)
        self.assertEqual(decode(output()[:0]), [])

    @unittest.skipUnless(torch.backends.mps.is_available(), 'Requires MPS')
    def test_identical_tensor_on_mps(self):
        x = torch.randn(3, 5, 7, 19, generator=torch.Generator().manual_seed(19))
        x[0, 0].zero_()
        y = x.to('mps')
        self.assertEqual(decode(y), decode(x))
        self.assertEqual([r['plain'] for r in decode(y)], list(best(y)))


if __name__ == '__main__':
    unittest.main()

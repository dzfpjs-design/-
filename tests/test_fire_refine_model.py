"""Synthetic-only tests for the offline plume crop, refinement and ranking experiment."""
import math
from pathlib import Path
import unittest
from unittest.mock import patch

try:
    import numpy as np
    import torch
    from scripts import fire_refine_crops as crops
    from scripts import fire_refine_fit as fit
    from scripts import fire_refine_model as model
except ModuleNotFoundError as exc:
    if exc.name not in ('torch', 'numpy', 'cv2'):
        raise
    raise unittest.SkipTest('Requires the offline training environment') from exc


W, H, SIDE = crops.W, crops.H, crops.SIDE
TARGET = [120 / W, 96 / H, 130 / W, 104 / H]
DISTANT = [.76, .72, .78, .74]


def peak(box=TARGET, score=.8):
    return dict(box=box, score=score)


def record(stamp, zero=1000, box=TARGET, event='A', group='east', split='train'):
    return dict(stamp=stamp, t=stamp-zero, event=event, group=group, box=box, split=split)


class RegisteredCrops(unittest.TestCase):
    def test_matching_pixel_centers_on_anisotropic_grids(self):
        def positions(w, h):
            x = (np.arange(w, dtype=np.float32) + .5) * W / w
            y = (np.arange(h, dtype=np.float32) + .5) * H / h
            return np.stack(np.meshgrid(x, y), axis=2)

        region = (288, 192, SIDE)
        monitor = crops.cut(positions(W, H), region)
        native = crops.cut(positions(2*W, H//2), region)
        np.testing.assert_allclose(monitor, native, atol=1e-5)
        np.testing.assert_allclose(native[0, 0], [288-SIDE/2+.5, 192-SIDE/2+.5])
        np.testing.assert_allclose(native[-1, -1], [288+SIDE/2-.5, 192+SIDE/2-.5])

    def test_edges_reflect_without_wrapping_and_restore_clips(self):
        image = np.arange(H*W, dtype=np.float32).reshape(H, W)
        n = SIDE // 2
        for center, index, corner in [((0, 0), 0, (n, n)), ((W, H), -1, (H-n-1, W-n-1))]:
            region = (*center, SIDE)
            self.assertEqual(crops.cut(image, region)[index, index], image[corner])
        self.assertEqual(crops.restore([0, 0, 1, 1], (0, 0, SIDE)), [0, 0, n/W, n/H])
        self.assertEqual(crops.restore([0, 0, 1, 1], (W, H, SIDE)), [1-n/W, 1-n/H, 1, 1])

    def test_normalized_backprojection_and_size_limits(self):
        np.testing.assert_allclose(crops.square(TARGET), (125, 100, 44))
        self.assertEqual(crops.square([0, 0, 1, 1])[2], 384)
        region = (130.5, 99.75, 89.25)
        local = crops.local(TARGET, region)
        self.assertAlmostEqual(local[0], .5 - 10.5/89.25)
        self.assertAlmostEqual(local[3], .5 + 4.25/89.25)
        np.testing.assert_allclose(crops.restore(local, region), TARGET)
        for box in ([0, 0, 0, 1], [-.001, .2, .3, .6], [0, .1, float('nan'), 1]):
            with self.assertRaises(ValueError):
                crops.square(box)

    def test_raw_frame_identity_size_and_color_order(self):
        desc = dict(size=[2, 2], packet='frame', rgb='unused')
        with patch.object(crops, 'read', return_value=[desc]):
            pair = crops.pixels(Path('.'), 'additional', [dict(packet='frame')])
            with self.assertRaises(ValueError):
                crops.pixels(Path('.'), 'additional', [dict(packet='other')])
        rgb = bytes([255, 0, 0, 0, 255, 0, 0, 0, 255, 255, 255, 255])
        with patch.object(crops, 'checked', return_value=rgb):
            np.testing.assert_array_equal(crops.gray(pair, 0), [[76, 150], [29, 255]])
        with patch.object(crops, 'checked', return_value=rgb[:-1]), self.assertRaises(ValueError):
            crops.gray(pair, 0)

    def test_modes_use_same_geometry_and_leave_missing_inputs_absent(self):
        x = np.full((H, W, 8), 49, dtype=np.uint8)
        raw = np.full((H//2, W*2), 180, dtype=np.uint8)
        with patch.object(fit, 'gray', return_value=raw) as read:
            for mode, expected in [('monitor', 49), ('native', 180)]:
                a, blank = fit.views([x, None], None, mode)
                self.assertIsNone(blank)
                tile = crops.chip(x, a, crops.square(TARGET))
                self.assertEqual(tile.shape, (SIDE, SIDE, 10))
                np.testing.assert_array_equal(tile[:, :, :8], 49)
                np.testing.assert_array_equal(tile[:, :, 8], expected)
                np.testing.assert_array_equal(tile[:, :, 9], 128)
            read.assert_called_once_with(None, 0)
        with self.assertRaises(ValueError):
            fit.views([], None, 'other')


class TrainingMaterial(unittest.TestCase):
    def test_grouped_by_event_and_timed_from_first_view_even_when_missing(self):
        # Camera east starts 30 s before west. Its unavailable picture still sets zero.
        rows = [record(1000), record(1059, 1030, group='west'),
                record(1060, 1030, group='west'), record(700, box=None),
                record(701, 1030, None, group='west'), record(1100, 1100, event='B'),
                record(1050, 1030, group='west')]
        guess = dict(peaks=[peak(), peak(DISTANT)])
        guesses = [None] + [guess] * 5 + [dict(peaks=[peak(DISTANT)])]
        early, later, clean = crops.pools(rows, guesses)
        self.assertEqual([[i for i, _ in group] for group in early], [[1, 6], [5]])
        self.assertEqual(early[0][0][1], [crops.square(TARGET)])
        self.assertEqual(early[0][1][1], [])  # real target stays available for training
        self.assertEqual(later, [[(2, [crops.square(TARGET)])]])
        self.assertEqual(clean, [[(3, [crops.square(TARGET), crops.square(DISTANT)])]])
        for invalid in (dict(split='valid'), dict(split='timeline'), dict(t=-1, stamp=999)):
            changed = rows.copy()
            changed[1] = dict(rows[1], **invalid)
            with self.assertRaises(ValueError):
                crops.pools(changed, guesses)
        with self.assertRaises(ValueError):
            crops.pools(rows, guesses[:-1])
        with self.assertRaises(ValueError):
            crops.pools(rows, guesses[:3] + [None] + guesses[4:])

    def test_random_windows_never_truncate_target_boxes(self):
        rng = np.random.default_rng(617)
        for box in (TARGET, [0, 0, 1/W, 1/H], [.82, .13, 1., 1.], [0., 0., 1., 1.]):
            for _ in range(120):
                region, label = crops.training_crop([], box, rng)
                self.assertTrue(crops.visible(label))
                self.assertTrue(0 < label[0] < label[2] < 1 and 0 < label[1] < label[3] < 1)
                np.testing.assert_allclose(crops.restore(label, region), box, atol=1e-14)

    def test_horizontal_mirror_and_sampling_ratios(self):
        class Flip:
            def random(self):
                return 0.

            def integers(self, limit):
                return 0

        region = (130, 100, SIDE)
        labels = crops.local(TARGET, region)
        x = np.zeros((H, W, 8), dtype=np.uint8)
        x[:, :, 0] = np.arange(W, dtype=np.uint16) % 255
        raw = x[:, :, 0]
        rows = [record(1000), record(1060), record(700, box=None)]
        bags = [[[(i, [region])]] for i in range(3)]
        images = [x, x.copy(), x.copy()]
        images[1][:, :, 7] = 1
        images[2][:, :, 7] = 2
        tiles, y = crops.batch(rows, images, [raw]*3, bags, Flip())
        np.testing.assert_array_equal(tiles[:, 0, 0, 7].numpy(), [0]*8 + [1]*24 + [2]*32)
        self.assertEqual(tuple(tiles.shape), (64, SIDE, SIDE, 10))
        np.testing.assert_array_equal(tiles[0].numpy(), crops.chip(x, raw, region)[:, ::-1])
        mirrored = [1, 1-labels[2], labels[1], 1-labels[0], labels[3]]
        np.testing.assert_allclose(y[:32].numpy(), np.tile(mirrored, (32, 1)))
        np.testing.assert_array_equal(y[32:].numpy(), 0)


class Refinement(unittest.TestCase):
    def test_real_forward_backward_and_absent_batch(self):
        with torch.random.fork_rng(devices=[]):
            torch.manual_seed(374)
            net = model.LocalPlume()
            inputs = torch.randint(256, (3, SIDE, SIDE, 10), dtype=torch.uint8)
            scores, boxes, heat, size = net(inputs)
            self.assertEqual(scores.shape, (3,))
            self.assertEqual(heat.shape, (3, SIDE//4, SIDE//4))
            self.assertTrue(torch.all(boxes[:, :2] < boxes[:, 2:]))
            target = torch.tensor([[1., .2, .3, .4, .6], [1., .4, .5, .43, .56], [0.]*5])
            loss = model.objective((scores, boxes, heat, size), target)
            self.assertTrue(torch.isfinite(loss))
            loss.backward()
            for part in (net.low, net.high, net.head):
                grads = [p.grad for p in part.parameters()]
                self.assertTrue(all(g is not None and torch.isfinite(g).all() for g in grads))
                self.assertGreater(sum(g.abs().sum().item() for g in grads), 0.)
            # Background carries classification loss but no fabricated regression target.
            prediction = net(inputs)
            negative = model.objective(prediction, torch.zeros_like(target))
            expected = torch.nn.functional.softplus(prediction[0]).mean()
            torch.testing.assert_close(negative, expected)

    def test_windows_preserve_peak_order_and_missing_frames(self):
        x = np.full((H, W, 8), 100, dtype=np.uint8)
        peaks = [peak(), peak(DISTANT, .3)]
        cache = model.windows([None, x], [None, x[:, :, 0]], [None, dict(peaks=peaks)])
        net = model.LocalPlume()
        empty, items = model.predict(net, cache, 2, 'cpu')
        self.assertFalse(net.training)
        self.assertEqual(empty, [])
        self.assertEqual([item['original'] for item in items], [TARGET, DISTANT])
        self.assertEqual([item['source'] for item in items], [.8, .3])
        for item in items:
            self.assertTrue(0 <= item['score'] <= 1)
            self.assertTrue(all(0 <= v <= 1 for v in item['box']))
        missing = model.windows([None], [None], [None])
        self.assertEqual(model.predict(net, missing, 1, 'cpu'), [[]])
        self.assertEqual(model.choices([], .8, .9), dict(original=None, fixed=None, order=None, joint=None))
        for bad in (([x], [None], [None]), ([None], [], [None])):
            with self.assertRaises(ValueError):
                model.windows(*bad)

    def test_chunk_boundary_and_nonfinite_output(self):
        class Probe(torch.nn.Module):
            def __init__(self):
                super().__init__()
                self.sizes = []
                self.value = 0.

            def forward(self, x):
                self.sizes.append(len(x))
                return torch.zeros(len(x)), torch.full((len(x), 4), self.value)

        tile = torch.zeros(1, SIDE, SIDE, 10, dtype=torch.uint8)
        place = (0, crops.square(TARGET), peak())
        cache = (tile.expand(257, -1, -1, -1), [place]*256 + [(2, *place[1:])])
        net = Probe()
        output = model.predict(net, cache, 3, 'cpu')
        self.assertEqual(net.sizes, [256, 1])
        self.assertEqual(list(map(len, output)), [256, 0, 1])
        self.assertFalse(output[2][0]['valid'])
        self.assertEqual(output[2][0]['box'], TARGET)
        for invalid in ((None, [place]), (tile[:, :, :, :9], [place]), (tile, [])):
            with self.assertRaises(ValueError):
                model.predict(net, invalid, 1, 'cpu')
        for net.value in (math.inf, math.nan):
            with self.assertRaises(ValueError):
                model.predict(net, (tile, [place]), 1, 'cpu')

    def test_first_score_and_refinement_reranking_and_joint_cutoffs(self):
        high, low = peak(TARGET, .8), peak(DISTANT, .4)
        revised = [.25, .3, .7, .8]
        a = model.merge(high, -6., revised, crops.square(TARGET))
        b = model.merge(low, 5., revised, crops.square(DISTANT))
        self.assertEqual(a['source'], .8)
        self.assertEqual(high, peak(TARGET, .8))
        self.assertAlmostEqual(a['score'], 1 / (1 + math.exp(4.2) / 4))
        self.assertLess(a['score'], b['score'])
        self.assertNotEqual(a['box'], TARGET)
        self.assertNotEqual(b['box'], DISTANT)
        # Geometry and order still use the original top detector's acceptance.
        self.assertEqual(model.choices([a, b], .7, .99),
                         dict(original=TARGET, fixed=a['box'], order=b['box'], joint=None))
        self.assertEqual(model.choices([a, b], .85, .6),
                         dict(original=None, fixed=None, order=None, joint=b['box']))
        tied = dict(b, score=a['score'])
        self.assertEqual(model.choices([a, tied], .7, .8)['order'], a['box'])
        borderline = dict(a, source=.50 + 1e-5, score=.60 + 1e-5)
        self.assertFalse(any(model.choices([borderline], .5, .6).values()))

    def test_collapsed_projection_uses_original_and_extreme_logits_are_bounded(self):
        for source, logit in ((0., -1e8), (1., 1e8)):
            result = model.merge(peak(TARGET, source), logit, [0., .2, .1, .6], (0., 0., SIDE))
            self.assertFalse(result['valid'])
            self.assertEqual(result['box'], TARGET)
            self.assertEqual(result['source'], source)
            self.assertTrue(0 <= result['score'] <= 1)


class Calibration(unittest.TestCase):
    def test_only_validation_clean_pre_event_maxima_and_first_minute_events(self):
        rows, preds = [], []

        def add(stamp, scores, box=None, zero=1000, event='A'):
            rows.append(record(stamp, zero, box, event=event, split='valid'))
            preds.append([dict(peak(score=v), source=.8, original=TARGET) for v in scores])

        for i in range(49):
            add(600+i, [.1])
        add(700, [.1, .65])  # strongest candidate in the last eligible control
        add(701, [.95], zero=1040)
        add(500, [])  # unavailable observations cannot meet the minimum
        add(1000, [.91], TARGET)
        add(1059, [.86], TARGET, zero=1040)
        add(2000, [], TARGET, zero=2000, event='B')
        add(2060, [.82], TARGET, zero=2060, event='B')
        add(2070, [.65 + 1e-5], TARGET, zero=2060, event='B')
        result = fit.calibrate(rows, preds, .5)
        self.assertEqual(result, dict(limit=.65, negative=50, early=1, hits=3, overlap=3.))
        for invalid_rows, guesses in (
            (rows[1:], preds[1:]),
            (rows, preds[:-1]),
            (rows[:-1] + [dict(rows[-1], split='train')], preds),
        ):
            with self.assertRaises(ValueError):
                fit.calibrate(invalid_rows, guesses, .5)


if __name__ == '__main__':
    unittest.main()

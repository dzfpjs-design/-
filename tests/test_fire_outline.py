"""Camera and field records stay outside both research runtimes."""
from importlib.util import find_spec
from pathlib import Path
import tempfile
from unittest import TestCase, skipUnless

VISION = all(find_spec(k) for k in ('cv2', 'PIL', 'numpy'))
TRAIN = VISION and find_spec('torch') is not None
DETECT = VISION and find_spec('onnxruntime') is not None
if TRAIN:
    import numpy as np
    import torch
    from scripts import fire_outline_net as net, fire_outline_tiles as tiles, fire_outline_train as fit
    from scripts import fire_outline_predict as score, fire_outline_report as report
if DETECT:
    from scripts import fire_outline_independent as external, fire_outline_aspect as aspect

BOX = [.25, .25, .5, .5]
WRONG = [.6, .6, .8, .8]


@skipUnless(TRAIN, 'Requires native training runtime')
class OutlineTests(TestCase):
    def test_native_crop_has_only_one_present_and_three_past_grays(self):
        now = np.zeros((180, 240, 3), dtype=np.uint8)
        now[:] = [6, 22, 44]
        old = [np.full(now.shape[:2], k, np.uint8) for k in [25, 65, 112]]
        rect = tiles.region(BOX, 240, 180)
        arr = tiles.crop([now, *old], [(0., 0.)]*3, rect)
        self.assertEqual(arr.shape, (224, 224, 6))
        self.assertEqual(arr[100, 100, 1:].tolist(), [25, 65, 112, 6, 44])
        self.assertEqual(net.features(arr).shape, (12, 112, 112))
        np.testing.assert_allclose(net.project([0, 0, 1, 1], [.2, .3, .5, .35]), [.2, .3, .7, .65])

    def test_core_and_rect_share_edges_after_flip_but_have_distinct_masks(self):
        label = dict(box=BOX, size=[400, 200])
        args = net.target(label, [0, 0, 1, 1], [[105, 54], [115, 66], [170, 90]])
        b, m = net.transform(*args, True, True, 1, (0., 0.))
        c, n = net.transform(*args, False, True, 1, (0., 0.))
        np.testing.assert_allclose(b, [.5, .25, .75, .5])
        np.testing.assert_array_equal(b, c)
        self.assertTrue(0 < m.sum() < n.sum())
        self.assertEqual(m[:, :13].sum(), 0)
        weak = net.transform(args[0], None, True, True, 1, (0., 0.))
        np.testing.assert_array_equal(n, weak[1])
        with self.assertRaises(ValueError):
            net.target(label, [0, 0, 1, 1], [[105, 54], [115, 66], [401, 90]])

    def test_train_loss_backpropagates_to_edges_presence_and_mask(self):
        torch.set_num_threads(1)
        model = net.bounds.Bounds()
        truth = torch.tensor([BOX, [0.]*4])
        pred = model(torch.zeros(2, 12, 112, 112))
        for out in pred:
            out.retain_grad()
        value = net.loss(pred, truth, torch.zeros_like(pred[2]))
        self.assertTrue(torch.isfinite(value))
        value.backward()
        for out in pred:
            self.assertGreater(out.grad.abs().sum(), 0)

    def test_invalid_extent_never_becomes_a_valid_box_by_swapping_ends(self):
        self.assertIsNone(net.project([.8, .3, .2, .6], [0, 0, 1, 1]))
        self.assertIsNone(net.project([.1, .1, .3, .6], [-.5, .1, 1, 1]))
        with self.assertRaises(ValueError):
            net.project([.1, .1, float('nan'), .6], [0, 0, 1, 1])

    def test_split_checks_reject_date_pixels_or_camera_second_overlap(self):
        base = ({1}, {2}, {3})
        for i in range(3):
            other = [{4}, {5}, {6}]
            other[i] = base[i]
            with self.assertRaises(ValueError):
                tiles.replay.disjoint(base, other)
        for part in ('timeline', 'ridge', 'reserved'):
            with self.assertRaises(ValueError):
                fit.labeled(None, part)

    def test_unaligned_no_history_and_truth_crops_cannot_generate_results(self):
        rows = [dict(key=k, state=k) for k in ('unstable', 'unaligned', 'history')]
        result = net.predict({'rectangle': None}, rows, 'cpu')
        score.check(rows, result)
        with self.assertRaises(ValueError):
            score.check([dict(rows[0], training={})], result[:1])
        with self.assertRaises(ValueError):
            score.check(rows[::-1], result)
        result[0]['scores']['contour'] = dict(score=10., box=BOX)
        with self.assertRaises(ValueError):
            score.check(rows, result)

    def test_calibration_limits_both_controls_and_ties_are_not_prompts(self):
        tags = [('v', None, -301, 'valid'), ('h', None, None, 'ridge'),
                ('p', BOX, 60, 'valid'), ('q', BOX, 61, 'valid')]
        preds = [dict(key=k[0], scores=dict(contour=dict(score=s, box=BOX)))
                 for k, s in zip(tags, [1, 3, 3, 4], strict=True)]
        r = fit.calibrate(preds, tags, 'contour')
        self.assertEqual((r['cutoff'], r['rank'][:2]), (3, [0, 1]))
        with self.assertRaises(ValueError):
            fit.calibrate(preds[1:], tags[1:], 'contour')
        with self.assertRaises(ValueError):
            fit.calibrate(preds, tags[::-1], 'contour')
        self.assertIsNone(report.decision(None, preds[2]['scores']['contour'], r['cutoff']))
        self.assertEqual(report.decision(WRONG, preds[-1]['scores']['contour'], r['cutoff']), WRONG)

    def test_exclusive_failure_accounting_with_duplicate_views(self):
        def row(group, box, score, base=None, state='ok'):
            estimate = dict(score=score, box=box) if box else None
            return dict(group=group, state=state, truth=[BOX],
                        scores={'contour': estimate} if estimate else {},
                        signals={'contour': report.decision(base, estimate, 2)})
        rows = [row('a', WRONG, 3), row('a', BOX, 3), row('b', BOX, 2),
                row('c', BOX, 4, WRONG), row('d', WRONG, 3),
                row('e', None, 0), row('f', None, 0, state='unaligned')]
        self.assertEqual(report.breakdown(rows, 'contour', 2),
                         dict(reported=1, below_cutoff=1, occupied_by_base=1,
                              poor_overlap=1, no_extent=1, no_history_or_alignment=1))

    def test_storage_restart_and_tampering(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/'sample.json'
            stamp = tiles.seal(path, {'state': 'ok'})
            self.assertEqual(stamp, tiles.seal(path, {'state': 'ok'}))
            path.write_bytes(b'{}')
            with self.assertRaises(ValueError):
                tiles.read(path, stamp)
            with self.assertRaises(ValueError):
                tiles.seal(path, {'state': 'ok'})


@skipUnless(DETECT, 'Requires deployed ONNX runtime')
class ExternalFrames(TestCase):
    def test_paired_geometry_checks_dimensions_and_content(self):
        import numpy as np
        orig = np.zeros((720, 1280, 3), np.uint8)
        export = np.zeros((640, 640, 3), np.uint8)
        self.assertEqual(aspect.proportional(orig, export).shape, (360, 640, 3))
        with self.assertRaises(ValueError):
            aspect.proportional(orig, export+100)
        with self.assertRaises(ValueError):
            aspect.proportional(orig[:640], export)

    def test_normalization_and_multiple_smoke_targets(self):
        targets = external.boxes(b'0 .375 .375 .25 .25\n0 .9 .1 .1 .1')
        self.assertEqual(len(targets), 2)
        item = dict(primary=(.499, BOX), secondary=(.5, BOX), recovered=WRONG)
        result = external.evaluate(item, targets)
        self.assertFalse(result['primary']['proposed'])
        self.assertTrue(result['secondary']['located'])
        self.assertTrue(result['assisted']['proposed'])
        self.assertFalse(result['assisted']['located'])

    def test_unknown_classes_and_invalid_annotations_fail_closed(self):
        for raw in (b'', b'1 .5 .5 .2 .2', b'0 .2 .2 nan .1', b'0 .1 .9 .5 .5'):
            with self.assertRaises(ValueError):
                external.boxes(raw)

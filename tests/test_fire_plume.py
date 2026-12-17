"""Offline invariants for plume localization. No real weights or fire labels required."""
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest


VISION = all(find_spec(n) is not None for n in ('numpy', 'cv2', 'PIL'))
DENSE = VISION and find_spec('torch') is not None
if VISION:
    import numpy as np
    from scripts import fire_plume_inputs as inputs
if DENSE:
    import torch
    from scripts import fire_plume_model as model, fire_plume_train as train
    from scripts import fire_plume_policy as policy, fire_plume_predict as predict
    from scripts import fire_plume_results as results
    from scripts.fire_onset import lock, fingerprint, serialize

BOX = [.1, .1, .3, .3]
OTHER = [.6, .6, .9, .9]


def frame(at, **kw):
    return dict(dict(stamp=at, group='east', digest=str(at), size=[320, 240],
                     site='a', file='a.jpg', event='day'), **kw)


def decision(t, score=0., **kw):
    pred = {k: dict(score=score, box=BOX) for k in ('single', 'fused')}
    return dict(dict(stamp=t, group='east', key=str(t), state='ok', prediction=pred), **kw)


@unittest.skipUnless(VISION, 'Requires NumPy, OpenCV and Pillow')
class CausalInputs(unittest.TestCase):
    def test_nearest_reference_is_causal_and_unique(self):
        seq = [frame(t) for t in (0, 480, 660, 720)]
        self.assertEqual(inputs.prior(seq + [frame(721)], 3), [2, 1, 0])
        for bad in (dict(group='west'), dict(size=[321, 240]), dict(digest='720'), dict(stamp=721)):
            self.assertIsNone(inputs.prior(seq[:2] + [dict(seq[2], **bad), seq[3]], 3))
        self.assertIsNone(inputs.prior([frame(t) for t in (0, 570, 720)], 2))
        self.assertEqual(inputs.prior([frame(t) for t in (0, 420, 600, 720)], 3), [2, 1, 0])

    def test_camera_partition_refuses_reversal_and_reused_bytes(self):
        self.assertEqual(len(inputs.partition([frame(3), frame(1, group='other')])), 2)
        for bad in (frame(1), frame(4, digest='3', group='other'), frame(3, digest='new')):
            with self.assertRaises(ValueError):
                inputs.partition([frame(3), bad])

    def test_cache_rejects_wrong_type_hash_and_path_escape(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            cache = root / 'cache'
            cache.mkdir()
            for path in (root / 'x.npy', cache / 'x.npy'):
                np.save(path, np.zeros((2, 2, 12), dtype=np.float32))
                for digest in ('wrong', inputs.file_sha(path)):
                    with self.assertRaises(ValueError):
                        inputs.load(cache, dict(file=str(path), sha=digest))


@unittest.skipUnless(DENSE, 'Requires the CPU plume model runtime')
class DensePlume(unittest.TestCase):
    def test_decode_selects_one_peak_per_image_and_clips_to_extent(self):
        raw = torch.zeros((2, 5, 16, 16))
        raw[0, 0, 7, 8] = 5.
        raw[1, 0, 0, 0] = 6.
        first, second = model.peaks(raw)
        self.assertEqual(first['box'], [4.5/16, 3.5/16, 12.5/16, 11.5/16])
        self.assertEqual(second['box'][:2], [0., 0.])
        for bad in (float('nan'), float('inf'), 100.):
            raw[0, 1, 7, 8] = bad
            with self.assertRaises(ValueError):
                model.peaks(raw)

    def test_objective_background_has_no_regression_and_tiny_plume_has_gradient(self):
        raw = torch.zeros((2, 5, 8, 8), requires_grad=True)
        truth = torch.tensor([[0., 0., 0., 0.], [11., 9., 12., 10.]])
        loss = model.objective(raw, truth)
        self.assertTrue(torch.isfinite(loss))
        loss.backward()
        self.assertTrue(torch.isfinite(raw.grad).all())
        self.assertEqual(raw.grad[0, 1:].abs().sum().item(), 0.)
        self.assertGreater(raw.grad[1, 1:].abs().sum().item(), 0.)
        self.assertLess(raw.grad[1, 0, 2, 2].item(), 0.)
        self.assertTrue(torch.isfinite(model.objective(raw.detach(), torch.zeros_like(truth))))

    def test_validation_requires_matched_rows_and_strict_background_cutoff(self):
        rows = [frame(i, t=i-100, box=BOX if i>=100 else None) for i in range(102)]
        outputs = [decision(i, 4. if i<=100 else 5.) for i in range(102)]
        clean = predict.images_only(rows)
        self.assertTrue(all(set(r)=={'file','size','stamp','digest','site','group'} for r in clean))
        rules = predict.calibration(rows, outputs)
        self.assertEqual(rules['single']['limit'], 4.)
        self.assertEqual(rules['single']['hits'], 1)
        self.assertIsNone(predict.apply(rules, outputs[100]['prediction'], 'single'))
        for invalid in (outputs[:-1], outputs[::-1], [dict(outputs[0], group='west')]+outputs[1:]):
            with self.assertRaises(ValueError):
                predict.calibration(rows, invalid)
        with self.assertRaises(ValueError):
            predict.calibration(rows[1:], outputs[1:])

    def test_augmented_mirrors_do_not_count_as_independent_resolutions(self):
        entries = [dict(score=8., box=BOX), dict(score=7., box=BOX)]
        entries.extend(dict(score=-8., box=OTHER) for _ in range(6))
        self.assertEqual(predict.combine(entries)['support'], 1)
        entries[2] = dict(score=6., box=BOX)
        self.assertEqual(predict.combine(entries)['support'], 2)
        with self.assertRaises(ValueError):
            predict.combine(entries[:-1])

    def test_split_protects_all_independence_keys(self):
        a = frame(1)
        b = frame(2, group='g', site='b', event='day2')
        train.ensure_split([a], [b])
        for k in ('digest', 'group', 'site', 'event'):
            with self.assertRaises(ValueError):
                train.ensure_split([a], [dict(b, **{k:a[k]})])

    def test_local_policy_rejects_foreign_future_or_repeated_history(self):
        rules = dict(single=dict(limit=2., scale=1.))
        now = decision(700, 5.)
        rows = [decision(t) for t in (100, 220, 550)]
        self.assertEqual(policy.adapted(now, rows, rules), (BOX, 'review'))
        for t in (decision(701), decision(700), decision(99, group='west'), rows[0]):
            with self.assertRaises(ValueError):
                policy.adapted(now, rows+[t], rules)
        self.assertEqual(policy.adapted(now, [decision(99)]+rows[1:], rules)[1], 'warming')
        self.assertEqual(policy.adapted(now, rows+[decision(660, 4.8)], rules)[1], 'persistent')

    def test_join_multi_region_first_minute_and_prior_contamination(self):
        times = [-60, 0, 60, 61, 120]
        forecasts = [dict(key=str(t), stamp=1000+t, group='a', dual=None, single=BOX) for t in times]
        labels = [dict(digest=str(t), event='day', t=t, box_status=state, boxes=boxes)
                  for t,state,boxes in zip(times,['pre_onset','omitted','multiple','annotated',
                                                  'missing_annotation'],[[],[BOX],[OTHER,BOX],[BOX],[]])]
        stats = results.assess(results.join(forecasts, labels), 'single')
        self.assertEqual([stats[k] for k in ('prior_added','frames','early_hit','early_hit_frames',
                                              'first_without_prior','first_delays')], [1,2,1,1,0,[60]])
        for bad in (dict(t=2), dict(digest='other'), dict(box_status='invalid'),
                    dict(box_status='pre_onset', boxes=[])):
            changed = labels[:2]+[dict(labels[2], **bad)]+labels[3:]
            with self.assertRaises(ValueError):
                results.join(forecasts, changed)

    def test_locked_model_and_forecast_detect_changes_without_loading_weights(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            weight = root/'checkpoint.bin'
            weight.write_bytes(b'test fixture')
            lock(root/'protocol.json', dict(code={}))
            digest = inputs.file_sha(weight)
            lock(root/'model.json', dict(weights=weight.name, sha=digest,
                                         protocol=inputs.file_sha(root/'protocol.json')))
            code = inputs.file_sha(Path(predict.__file__))
            rules = {k:dict(limit=2.,scale=1.) for k in ('single','fused')}
            lock(root/'rule.json',dict(model=digest,code=code,rules=rules))
            seq = [frame(1)]
            stage = root/'fresh'
            stage.mkdir()
            lock(stage/'run.json',dict(weights=digest,code=code,sequence=fingerprint(serialize(seq))))
            records = [decision(1)]
            lock(stage/'predictions.json',dict(results=records,sha=fingerprint(serialize(records)),
                                               run=inputs.file_sha(stage/'run.json')))
            self.assertEqual(policy.stream(root,'fresh',seq)[0]['reason'],'warming')
            with self.assertRaises(ValueError):
                policy.stream(root,'fresh',[frame(2)])
            snapshot = stage/'predictions.json'
            original = snapshot.read_bytes()
            snapshot.write_bytes(original.replace(b'0.0', b'0.1'))
            with self.assertRaises(ValueError):
                policy.stream(root,'fresh',seq)
            snapshot.write_bytes(original)
            weight.write_bytes(b'changed')
            with self.assertRaises(ValueError):
                predict.checked_plan(root)

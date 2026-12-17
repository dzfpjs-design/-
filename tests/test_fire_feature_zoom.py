"""Check crop budget, source closure and strict second-boundary scoring without models."""
from importlib.util import find_spec
from unittest import TestCase, skipUnless
from unittest.mock import Mock
from pathlib import Path
from tempfile import TemporaryDirectory

VISION = all(find_spec(name) for name in ('cv2', 'numpy'))
if VISION:
    from scripts import fire_feature_zoom as zoom


@skipUnless(VISION, 'Local vision dependencies required')
class Zoom(TestCase):
    def test_cutoff_spread_and_area(self):
        box = [0, 0, .5, .12]
        item = dict(output=dict(temporal=dict(score=zoom.LIMIT, peak=[.5,.5,.8,.8], spread=box)))
        self.assertEqual(zoom.lead(item), box)
        self.assertTrue(zoom.permitted(box, None))
        self.assertFalse(zoom.permitted(box, [.1, .1, .3, .3]))
        self.assertFalse(zoom.permitted([0, 0, .5, .121], None))
        self.assertFalse(zoom.permitted([0, 0, .51, .05], None))
        item['output']['temporal']['score'] -= .0001
        self.assertIsNone(zoom.lead(item))

    def test_checkpoint_cannot_cross_images_or_plans(self):
        sample = dict(sha256='frame')
        pool = Mock()
        pool.map.return_value = [dict(key='frame', score=.7, box=[.1,.2,.2,.3])]
        with TemporaryDirectory() as tmp:
            file = Path(tmp)/'one.json'
            tasks = [(None, sample, None)]
            a = zoom.checkpoint(file, 'plan', tasks, pool)
            self.assertEqual(a, zoom.checkpoint(file, 'plan', tasks, pool))
            pool.map.assert_called_once()
            with self.assertRaises(ValueError):
                zoom.checkpoint(file, 'changed', tasks, pool)
            with self.assertRaises(ValueError):
                zoom.checkpoint(file, 'plan', [(None, dict(sha256='other'), None)], pool)
            file.write_bytes(file.read_bytes().replace(b'0.7', b'0.6'))
            with self.assertRaises(ValueError):
                zoom.checkpoint(file, 'plan', tasks, pool)

    def test_reported_crop_is_graded_not_original_lead(self):
        target = [0, 0, .2, .2]
        new_box = [.08, 0, .28, .2]  # IoU 3/7 passes confirmation, fails localization.
        self.assertTrue(zoom.crop.accepted(target, dict(box=new_box, score=.5)))
        row = dict(group='a', key='frame', weak=True, truth=[target], kind='annotated',
                   reported=new_box, base=None, temporal=target, seconds=60)
        result = zoom.measure([row])
        self.assertEqual(result['weak_hits'], 0)
        result = zoom.measure([dict(row, reported=target)])
        self.assertEqual((result['weak_hits'], result['strict'], result['early_no_prior']), (1, 0, 1))

    def test_prior_and_continuous_spans_are_separate(self):
        target = [0, 0, .25, .25]
        point = dict(group='a', key='t', truth=[target], kind='annotated', weak=True,
                     reported=target, base=None, seconds=59)
        before = dict(point, key='n', truth=[], kind='pre_onset', seconds=-60)
        days = [dict(before, kind='continuous', group='b', seconds=None, key=str(t), stamp=t)
                for t in (10, 310, 611)]
        got = zoom.measure([point, before, *days])
        self.assertEqual((got['weak_strict'], got['weak_strict_no_prior']), (1, 0))
        self.assertEqual((got['prior'], got['spans'], got['daily_hints']), (1, 2, 3))

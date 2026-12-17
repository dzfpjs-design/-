"""Read-only gallery assembly and optional private audit checks."""
from pathlib import Path
import os
from unittest import TestCase, skipUnless

from scripts import fire_feature_gallery as gallery


TRUTH = [0.1, 0.2, 0.3, 0.4]
OTHER = [0.7, 0.8, 0.8, 0.9]
GROUP = '20190801_FIRE_lp-w-mobo-c'


def example(**changes):
    return dict(dict(key='frame', group=GROUP, seconds=0, stamp=1000, truth=[TRUTH],
                     temporal=TRUTH, base=None, best=TRUTH, kind='annotated',
                     refs=['prior', 'near'], weak=True), **changes)


def images():
    return {'frame': dict(group=GROUP, stamp=1000, src='../image.jpg'),
            'near': dict(group=GROUP, stamp=940, src='../other.jpg'),
            'prior': dict(group=GROUP, stamp=700, src='../old.jpg')}


class ReviewGallery(TestCase):
    def test_preserve_original_even_when_new_model_overlaps_better(self):
        frame = gallery.shot(example(base=OTHER), images())
        self.assertEqual(frame['status'], 'off')
        self.assertEqual(frame['base'], OTHER)
        self.assertIsNone(frame['added'])
        self.assertIsNone(frame['best'])
        self.assertEqual([p['ago'] for p in frame['refs']], [60, 300])

    def test_labels_do_not_promote_untriggered_candidates(self):
        frame = gallery.shot(example(temporal=None), images())
        self.assertEqual(frame['status'], 'none')
        self.assertIsNone(frame['added'])
        self.assertEqual(frame['best'], TRUTH)
        self.assertEqual(gallery.shot(example(truth=[OTHER, TRUTH]), images())['status'], 'gain')

    def test_time_window_and_camera_day_not_frame_count(self):
        rows = [example(seconds=t) for t in (60, 61, 0)]
        groups = gallery.assemble(rows, images())['groups']
        self.assertEqual(len(groups), 1)
        self.assertEqual(len(groups[0]['photos']), 2)
        self.assertTrue(groups[0]['weak'])
        self.assertNotIn('mobo', groups[0]['site'])

    def test_continuous_excludes_overlapping_base_and_never_claims_false_alarm(self):
        extra = example(truth=[], seconds=None, kind='continuous')
        payload = gallery.assemble([extra, dict(extra, base=OTHER), dict(extra, temporal=None)], images())
        self.assertEqual(payload['total'], 2)
        self.assertEqual(len(payload['hours'][0]['photos']), 1)
        self.assertEqual(payload['hours'][0]['photos'][0]['status'], 'day')
        self.assertEqual(payload['groups'], [])

    def test_no_future_or_cross_camera_reference(self):
        for change in (dict(stamp=1000), dict(stamp=1010), dict(group='other')):
            index = images()
            index['near'].update(change)
            with self.assertRaises(ValueError):
                gallery.shot(example(), index)
        with self.assertRaises(ValueError):
            gallery.shot(example(refs=['near', 'near']), images())

    def test_geometry_and_markup(self):
        self.assertTrue(gallery.located([0, 0, 1, 1], [0, 0, .5, 1]))
        with self.assertRaises(ValueError):
            gallery.shot(example(temporal=[0, 0, 1, float('nan')]), images())
        page = gallery.render(dict(groups=['</script><img src="hostile">']))
        self.assertNotIn('<img src="hostile">', page)
        self.assertNotIn('/*PAYLOAD*/', page)
        self.assertIn("default-src 'none'", page)


@skipUnless(os.getenv('GA_FIRE_RESEARCH'), 'Requires the private frozen archive')
class FrozenArchive(TestCase):
    def test_actual_counts_and_saved_page(self):
        root = Path(os.environ['GA_FIRE_RESEARCH']).resolve()
        directory = root / '时序特征定位'
        payload = gallery.load(root, directory / 'audit.json')
        groups = payload['groups']
        self.assertEqual((len(groups), sum(g['weak'] for g in groups)), (28, 22))
        self.assertEqual(sum(len(g['photos']) for g in groups), 49)
        self.assertEqual(sum(g['state'] == 'base' for g in groups), 1)
        self.assertEqual(sum(g['state'] == 'gain' and g['weak'] for g in groups), 4)
        self.assertEqual(sum(len(g['photos']) for g in payload['hours']), 717)
        self.assertEqual(payload['total'], 770)
        self.assertEqual(gallery.render(payload),
                         (directory / '烟羽变化核对.html').read_text(encoding='utf-8'))

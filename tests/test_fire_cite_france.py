"""CITE-R manual boundary replay on the previously opened stills."""
import os
from pathlib import Path
from unittest import TestCase, skipUnless

from scripts import fire_cite_france as review

ROOT = os.getenv('GA_FIRE_CITE_FRANCE')


def row():
    return dict(camera_id='ridge',sequence_name='ridge',official_split='train',
                panel_times='2024-01-01 00:00:01|2024-01-01 00:00:03',panel_count='2',
                manual_decision='valid_interval',human_L_panel='1',human_R_panel='2',
                recommended_use='primary_interval',official_transition_R_time='2024-01-01 00:00:03')


def frame(second, camera='ridge'):
    return dict(file=f'frames/site_{camera}_2024-01-01T00-00-{second:02}.jpg',stamp=1704067200+second)


def entry(show):
    box = [0,0,.5,.5]
    return dict(alarm=show,boxes=([box]*3 if show else [None]*3)),[box]


class BoundaryTests(TestCase):
    def test_exact_camera_and_second_only(self):
        groups = [dict(key='a',frames=[frame(2),frame(3,'other')])]
        self.assertFalse(review.align([row()],groups))
        groups[0]['frames'].append(frame(3))
        self.assertEqual(set(review.align([row()],groups)),{'a'})
        with self.assertRaises(ValueError):
            review.align([row(),row()],groups)
        groups[0]['frames'].append(frame(3))
        with self.assertRaises(ValueError):
            review.align([row()],groups)

    def test_manual_one_based_endpoints_and_gaps(self):
        src = row()
        self.assertEqual(review.classify(src,[1,3],{1,3})['kind'],'primary')
        self.assertEqual(review.classify(src,[1,3],{1,4})['kind'],'missing_endpoint')
        self.assertEqual(review.classify(src,[1,3],{1,2,3})['kind'],'intervening')
        self.assertEqual(review.classify(src,[1,62],{1,62})['kind'],'wide')
        with self.assertRaises(ValueError):
            review.classify(src|dict(human_L_panel='0'),[1,3],{1,3})

    def test_first_visible_but_left_censored_is_not_timed(self):
        for label in ('starts_positive','no_visible_smoke','uncertain'):
            self.assertEqual(review.classify(row()|dict(manual_decision=label),[],{}),dict(kind=label))

    def test_reading_after_last_clear_minute_is_not_proven_timely(self):
        ref = dict(left=0,right=15)
        facts = {0:entry(False),15:entry(False),61:entry(True)}
        v = review.measure(facts,ref,'alarm')
        self.assertTrue(v['by_right_minute'])
        self.assertFalse(v['by_left_minute'])
        facts[60] = entry(True)
        self.assertTrue(review.measure(facts,ref,'alarm')['clean'])
        facts[0] = entry(True)
        self.assertFalse(review.measure(facts,ref,'alarm')['clean'])

    @skipUnless(ROOT,'Needs French development files and manual protocol')
    def test_pinned_archive(self):
        root = Path(ROOT)
        folder = root/'首烟与连续值守实测-0130'
        result = review.compare(root,folder)
        self.assertEqual(result,review.load(folder/'法国起点/comparison.json',
            '1c4288414de2816a57cc739383c477c04af55049011e1dcf97f2240139721434'))
        self.assertEqual(result['primary']['n'],9)
        self.assertEqual(result['primary']['alarm']['clean'],7)
        self.assertEqual(result['conflicts']['boxes'],74)
        self.assertEqual(result['earlier_first_panel']['earlier'],54)

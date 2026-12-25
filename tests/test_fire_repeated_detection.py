"""Timing distinctions for opened photos and unlabeled watch days."""
from unittest import TestCase

from scripts.fire_repeated_detection import candidates,measure


def sample(t,*,stream='camera',primary=.8,secondary=.4,area=(.3,.2,.5,.4),truth=()):
    return dict(primary=primary,secondary=secondary,primary_box=area,anchor=area,truth=truth,
                stamp=t,t=t,stream=stream,population='pictures')


class Paired(TestCase):
    def test_wait_never_credits_a_future_confirmation(self):
        example = sample(30)
        first = dict(example,truth=[example['primary_box']])
        later = dict(first,t=90,stamp=90)
        result = measure([later,first])
        self.assertEqual(result['pictures']['frames']['pair65_located'],1)
        self.assertNotIn('pair65',result['us_first_minute']['frames'])
        self.assertNotIn('pair10',result['pictures']['frames'])
        self.assertEqual(result['us_first_minute']['streams']['primary_located'],1)

    def test_missing_and_unlabeled_frames_never_become_correct_locations(self):
        results = measure([sample(1),sample(2,primary=.1),sample(3),sample(4)])
        self.assertEqual(results['pictures']['frames']['pair10'],1)
        self.assertNotIn('primary_located',results['pictures']['frames'])
        self.assertNotIn('us_first_minute',results)

    def test_rules_require_same_camera_nearby_boxes_and_monotone_time(self):
        for old in (sample(0),sample(100),sample(105,area=(.6,.6,.7,.7))):
            self.assertIsNone(candidates(sample(111),old)['pair10'])
        self.assertIsNotNone(candidates(sample(111),sample(101))['pair10'])
        self.assertIsNotNone(candidates(sample(111),sample(46))['pair65'])
        self.assertIsNone(candidates(sample(111),sample(0))['pair65'])
        for bad in (sample(10,stream='other'),sample(11),sample(12)):
            with self.assertRaises(ValueError):
                candidates(sample(11),bad)
        self.assertNotIn('pair10',measure([sample(1),sample(2,stream='other')])['pictures']['frames'])

    def test_secondary_is_supplemental_and_preserves_the_primary(self):
        old = sample(1,primary=.1,secondary=.9)
        new = sample(10,primary=.4,secondary=.6)
        paired = candidates(new,old)
        self.assertIsNone(paired['primary'])
        self.assertEqual(paired['primary_plus_secondary_pair65'],new['anchor'])
        first = sample(12,area=(.7,.7,.9,.9))
        self.assertEqual(candidates(first,new)['primary_plus_secondary_pair65'],first['primary_box'])
        with self.assertRaises(ValueError):
            candidates(dict(new,anchor=None),old)

"""Frame timing, mixed alarms, censored onset and geometry without a detector or database."""
import unittest

from scripts.fire_event_timing import first_decisions, pair, summarize, view

BOX = [.1, .1, .3, .3]
OTHER = [.65, .65, .75, .75]


def sample(t, score=0., box=None, truth=None, aux=0.):
    kind = 'pre_onset' if t < 0 else ('annotated' if truth else 'missing_annotation')
    return dict(group='g', part='fresh', t=t, stamp=1500+t, kind=kind, **pair(score, aux, box, truth or []))


class TimingTest(unittest.TestCase):
    def test_first_warning_is_not_best_location_or_first_alarm(self):
        result = view([sample(-60), sample(0, .21, OTHER, [BOX]), sample(60, .5, BOX, [BOX])])
        early = result['windows']['archive']
        self.assertEqual(early['follow_up']['raw'], 0)
        self.assertEqual(early['follow_up']['localized'], 60)
        self.assertEqual(early['alarm']['raw'], 60)
        self.assertIsNone(result['windows']['archive_strict']['alarm']['raw'])
        first = first_decisions([result], 'archive')
        self.assertEqual(first['review_leads_alarm_s'], [60])
        self.assertEqual(first['follow_up']['localized'], 0)
        self.assertEqual(first['alarm']['localized'], 1)

    def test_multiple_labels_and_tiny_prediction(self):
        tiny = [.18, .18, .22, .22]
        result = pair(.4, .2, tiny, [OTHER, BOX])
        self.assertTrue(result['center'] and result['review_only'])
        self.assertLess(result['iou'], .5)
        self.assertFalse(result['alarm'])
        self.assertFalse(pair(.5, 0, BOX, [OTHER])['center'])

    def test_missing_annotation_preserves_trigger_not_location(self):
        result = view([sample(-60), sample(0, .6, BOX), sample(180, .76, BOX, [BOX])])
        early = result['windows']['archive']
        self.assertEqual(early['alarm']['raw'], 0)
        self.assertIsNone(early['alarm']['center'])
        self.assertEqual(summarize([result], 'archive')['with_box'], 0)
        later = result['windows']['first_label']
        self.assertEqual(later['alarm']['localized'], 0)
        self.assertEqual(later['prior']['alarm'], -180)
        self.assertEqual(first_decisions([result], 'whole')['alarm']['localized'], 0)
        self.assertIsNone(view([sample(0)])['windows']['first_label'])

    def test_prior_weakness_and_prior_review_separate(self):
        a = view([sample(-70, aux=.5), sample(0, .8, BOX, [BOX])])
        b = view([sample(-50, .2, OTHER), sample(0, .8, BOX, [BOX])])
        c = view([sample(0, .8, BOX, [BOX])])
        hits = summarize([a, b, c], 'archive')['alarm']['raw']
        self.assertEqual(hits, dict(hit=3, without_prior=2, without_prior_follow_up=1))
        self.assertEqual(first_decisions([a,b,c], 'archive')['alarm']['without_any_prior'], 0)

    def test_no_early_sample_is_not_a_negative(self):
        result = view([sample(-3), sample(92, .2, None, [BOX])])
        self.assertEqual(first_decisions([result], 'archive')['no_response'], 0)
        self.assertEqual(first_decisions([result], 'whole')['no_response'], 1)
        self.assertEqual(first_decisions([result], 'whole')['no_candidate'], 0)
        self.assertTrue(pair(.2, None, None, [])['weak_only'])

    def test_bad_clock_or_score_rejected(self):
        for rows in ([sample(0), sample(0)], [sample(0), dict(sample(60), stamp=1666)]):
            with self.assertRaises(ValueError):
                view(rows)
        for score, aux, box in ((.5, 0, None), (.1, None, None), (float('nan'), 0, None), (.8, 0, [0]*4)):
            with self.assertRaises(ValueError):
                pair(score, aux, box, [BOX])

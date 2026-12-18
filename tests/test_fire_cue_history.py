"""Retrospective display-only comparison. No camera, PG or model access."""
from unittest import TestCase

from scripts import fire_cue_history as history


class TestHistoricalCue(TestCase):
    a = [0, 0, .25, .25]
    b = [0, 0, .125, .125]  # IoU exactly .25

    def row(self, **kw):
        return dict(dict(key='k', base=None, alarm=False, score=.2, aux=.05, cue=None,
                         truth=[self.b], t=60, group='first', kind='annotated'), **kw)

    def test_score_and_agreement_boundaries(self):
        self.assertEqual(history.cue(self.row(), self.a, self.b), self.a)
        self.assertEqual(history.cue(self.row(aux=.2), self.a, self.b), self.a)
        self.assertEqual(history.cue(self.row(aux=None, restored=.499), self.a, self.b), self.b)
        for changes in (dict(score=.199),dict(aux=.049),dict(score=.5),dict(aux=.5),
                        dict(alarm=True),dict(base=self.b),dict(aux=None),dict(score=float('nan'))):
            with self.subTest(changes):
                self.assertIsNone(history.cue(self.row(**changes), self.a, self.b))

    def test_both_boxes_must_be_valid_local_and_intersect(self):
        for invalid in ([0,0,.3,.5], [0,0,.125,.124], [0,0,.25], [0,.25,.25,.25],
                        [True,0,.5,.5], [.5,.5,.75,.75], [0,0,1.01,.25], None):
            with self.subTest(invalid):
                self.assertIsNone(history.cue(self.row(), self.a, invalid))
                self.assertIsNone(history.cue(self.row(), invalid, self.a))

    def test_unmarked_images_are_not_false_positives(self):
        rows = [self.row(addition=self.b), self.row(addition=self.a, t=61),
                self.row(addition=self.a, t=0, truth=[], kind='missing_annotation'),
                self.row(addition=self.a, t=-30, truth=[], kind='pre_onset')]
        stats = history.measures(rows)
        self.assertEqual(stats['all']['added'], 4)
        self.assertEqual(stats['all']['marked_added'], 2)
        self.assertEqual(stats['all']['iou50'], 1)
        self.assertEqual(stats['all']['iou10'], 2)
        self.assertEqual(stats['unknown']['pre_onset']['added'], 1)
        self.assertEqual(stats['unknown']['missing_annotation']['added'], 1)
        self.assertEqual(stats['early']['added'], 1)
        self.assertEqual(stats['early_groups']['gain'], 1)
        rows.append(self.row(base=self.b))
        self.assertEqual(history.measures(rows)['early_groups']['gain'], 0)

    def test_reject_mixed_frame_sets_and_never_overwrite_a_hint(self):
        packet = dict(frames=history.score.FRAMES, weak=history.WEAK, original=history.prior.ORIGINAL,
                      rows={'k':dict(boxes=[self.a,self.b])}, excluded={})
        row = self.row()
        history.restore([row], packet)
        self.assertEqual(row, self.row(addition=self.a))
        for changes in (dict(rows={}), dict(excluded={'k':{}}), dict(frames='other')):
            with self.subTest(changes), self.assertRaises(ValueError):
                history.restore([self.row()], {**packet,**changes})
        with self.assertRaises(ValueError):
            history.restore([self.row(cue=self.b)], packet)

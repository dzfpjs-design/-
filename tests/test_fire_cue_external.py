"""Synthetic inputs only; no public archive or model weights required."""
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock,patch

from scripts import fire_cue_external as trial

BOX = [.2,.2,.3,.3]
OTHER = [.7,.7,.8,.8]


def sample(score=.1,aux=.6,box=BOX):
    return dict(score=score,box=BOX,aux=aux,aux_box=box,key=sha256(b'fixture').hexdigest(),file='a.jpg')


def verdict(label='unknown',truth=None,old=False,confirmed=True):
    item = dict(primary=.7 if old else .1,primary_box=BOX if old else None,restored=False,
                crop=None if old else dict(score=.6,box=BOX,confirmed=confirmed))
    return trial.evaluate(item,dict(label=label,truth=truth or []))


class External(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        (self.root/'a.jpg').write_bytes(b'fixture')
        self.pair = SimpleNamespace(primary=Mock(),secondary=Mock(return_value=(.6,BOX)))

    def test_primary_and_large_box_never_rechecked(self):
        with patch.object(trial,'_decode',side_effect=AssertionError('unexpected decoding')):
            for item in (sample(score=.5,box=None),sample(aux=.49),sample(box=[0,0,1,1])):
                self.assertIsNone(trial.probe(self.root,item,self.pair)['crop'])
        self.pair.secondary.assert_not_called()
        self.pair.primary.assert_not_called()
        old = verdict('smoke',[BOX],old=True)
        self.assertTrue(old['alarm'] and old['trial_alarm'] and old['located'])
        self.assertFalse(old['added'])

    def test_missing_secondary_requires_exact_score_and_same_original(self):
        with patch.object(trial,'_decode',return_value='pixels'),patch.object(trial.crop,'recheck') as recheck:
            item = trial.probe(self.root,sample(box=None),self.pair)
            self.assertTrue(item['restored'])
            recheck.assert_called_once_with('pixels',BOX,self.pair.primary)
            self.pair.secondary.return_value = (.601,BOX)
            with self.assertRaisesRegex(ValueError,'restore'):
                trial.probe(self.root,sample(box=None),self.pair)
            (self.root/'a.jpg').write_bytes(b'wrong original')
            with self.assertRaisesRegex(ValueError,'changed'):
                trial.probe(self.root,sample(),self.pair)
            self.assertEqual(recheck.call_count,1)

    def test_absent_or_extra_annotation_cannot_change_a_negative(self):
        rows = [verdict(),verdict('clear'),verdict('smoke',[OTHER]),verdict('smoke',[OTHER,BOX]),
                verdict('clear',confirmed=False),verdict('smoke',[BOX],old=True)]
        totals = trial.metrics(rows)
        self.assertEqual([totals[k] for k in ('rechecked','reached','confirmed','confirmed_clear',
                                              'confirmed_located','confirmed_unknown','confirmed_unmatched',
                                              'original','trial','trial_located')],[5,5,4,1,1,1,1,1,5,2])
        self.assertEqual(totals['located_fraction_of_labeled_additions'],1/3)
        self.assertIsNone(trial.metrics([verdict()])['located_fraction_of_labeled_additions'])
        for label,truth in [('smoke',[]),('clear',[BOX]),('unknown',[BOX])]:
            with self.assertRaises(ValueError):
                verdict(label,truth)

    def test_camera_groups_keep_time_and_source(self):
        mark = verdict('smoke',[BOX])
        rows = [dict(mark,t=t,group='a',part=part) for t,part in
                [(-1,'pre'),(0,'first'),(60,'first'),(60,'second'),(60.01,'late')]]
        rows.append(dict(verdict(),t=7,part='third',group='a'))
        counts = trial.first_minute(rows)
        self.assertEqual((counts['images'],counts['marked_groups'],counts['trial_located_groups'],
                          counts['original_located_groups']),(3,2,2,0))

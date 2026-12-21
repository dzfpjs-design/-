"""Prevent CITE-R replays from being credited as new, unseen incidents."""
from collections import defaultdict
import os
from pathlib import Path
from unittest import TestCase, skipUnless

from scripts import fire_cite_overlap as lineage
from scripts.fire_occurrence_source import verified_json

ROOT = os.getenv('GA_FIRE_CITE_CLOCK')
PIN = 'cdf87e9ee900676259ab30f27fe0f639ae1a339f13126db500bc02b3dc524558'


class LineageTests(TestCase):
    def setUp(self):
        name = '20200604_TEST_cam'
        self.row = dict(name=name,role='onset',camera='cam',split='test',frames=[dict(epoch=1598900418)])
        self.public = ({name:'test'}, {}, set(), {})
        self.prior = (defaultdict(set),defaultdict(set),defaultdict(set))
        self.overlap = dict(quarantined=[],distinct_dates=[])

    def check_row(self):
        row, = lineage.classify([self.row],self.overlap,self.public,self.prior)
        return row

    def test_unlisted_exposure_is_still_train(self):
        self.public[0].clear()
        self.public[1][self.row['name']] = {1598900418}
        result = self.check_row()
        self.assertEqual(result['smokey_split'],'unlisted')
        self.assertEqual(result['smokey_train_frames'],1)
        self.assertFalse(result['retained'])

    def test_project_and_author_masks_and_pyro_are_separate(self):
        self.assertTrue(self.check_row()['retained'])
        self.row['split'] = 'train'
        self.assertTrue(self.check_row()['before_pyro'])
        self.assertFalse(self.check_row()['retained'])
        self.prior[1]['20200604'].add('old')
        self.prior[2]['cam',1598900418].add('a'*64)
        self.public[2].add(self.row['name'])
        self.public[3][self.row['name']] = {1598900418,1600000000}
        result = self.check_row()
        self.assertEqual(result['prior_day'],['old'])
        self.assertEqual(result['prior_exact'],[])
        self.assertEqual(result['prior_sha_count'],1)
        self.assertTrue(result['correction'])
        self.assertFalse(result['before_pyro'])
        self.assertEqual(result['omitted_frames'],1)

    def test_shared_epoch_excludes_onset_too(self):
        self.overlap['quarantined'] = [dict(name='negative',same_camera_epochs={self.row['name']:1})]
        self.assertIn('conflicting_clock',self.check_row()['reasons'])

    def test_epoch_deduplication_and_invalid_suffix(self):
        index = lineage.exposures(['s/1598900418_-00100','s/1598900418_+00060'])
        self.assertEqual(index['s'],{1598900418})
        with self.assertRaises(ValueError):
            lineage.exposures(['s/1598900418-extra'])

    @skipUnless(ROOT,'Set GA_FIRE_CITE_CLOCK for private lineage metadata')
    def test_inventory_and_frame_level_overlap(self):
        base = Path(ROOT)
        proof = verified_json(base/'lineage.json',PIN)
        self.assertFalse(proof['field_evidence'] or proof['acceptance'])
        self.assertFalse(proof['independent_image_digest_comparison'])
        rows = proof['records']
        frames = verified_json(base/'clock.json',proof['clock'])['records']
        self.assertEqual([v['name'] for v in rows],[v['name'] for v in frames])
        self.assertEqual(len(rows),149)
        self.assertFalse(proof['remaining_onset'] or proof['remaining_no_smoke'])
        self.assertTrue(all(v['reasons'] and not v['retained'] for v in rows))
        self.assertEqual(sum(v['smokey_train_frames'] for v in rows if v['role']=='onset'),5008)
        self.assertEqual(sum(v['omitted_frames'] for v in rows if v['role']=='onset'),230)
        residual, = [v for v in rows if v['smokey_split']!='train' and v['smokey_train_frames']]
        self.assertEqual(residual['name'],'20180827_Holyflareup_sp-e-mobo-c')
        self.assertEqual(residual['smokey_train_frames'],79)

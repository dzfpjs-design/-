"""Tests for the projection, separation of score/label, and spatial comparison."""
from importlib.util import find_spec
import json
import os
from pathlib import Path
import unittest

READY=all(find_spec(p) for p in ('numpy','PIL'))
if READY:
    import numpy as np
    from scripts import fire_aus_replay as trial, fire_aus_audit as audit
    from scripts import fire_aus_controls as controls, fire_aus_overlap as overlap

EMPTY=(0,None)
LEFT=[.47,.23,.49,.245]
RIGHT=[.71,.53,.72,.54]
REPORT='2f945ae93c757d9cddea9e9217b3c98ba6489b281582900ff6481deb3b47c3b8'


@unittest.skipUnless(READY, 'Requires the offline image evaluation environment')
class TestAusReplay(unittest.TestCase):
    def test_corners_project_to_source_for_both_aspect_ratios(self):
        full=[0,0,1,1]
        self.assertEqual(controls.parts((3840,2160)),trial.VIEWS[1:])
        for i,view in enumerate(trial.VIEWS[1:]):
            expected=trial.project(view,full)
            self.assertEqual(controls.project(view,trial.FULL[2:],full),expected)
            self.assertEqual(expected[0],.4*(i%2))
            self.assertEqual(expected[1],.4*(i//2))
        odd=(3072,2048)
        edge=controls.parts(odd)[-1]
        self.assertEqual(controls.project(edge,odd,full)[2:],[1,1])
        with self.assertRaises(ValueError):
            trial.project(trial.FULL,[0,0,1.1,.6])
        self.assertIsNone(trial.project(trial.FULL,None))

    def test_no_ground_truth_choice_between_higher_wrong_and_lower_correct(self):
        votes=[[(.8,LEFT),(.9,LEFT),EMPTY],[(.99,RIGHT),(.95,RIGHT),EMPTY]]
        self.assertEqual(trial.ballot(votes),RIGHT)
        self.assertIsNone(trial.ballot([[(.9,LEFT),(.9,RIGHT),EMPTY]]))
        self.assertIsNone(trial.ballot([[(.49,LEFT),(.95,LEFT),EMPTY]]))

    def test_partial_overlap_is_distinct_from_placing_the_center_in_smoke(self):
        mask=np.zeros((20,30),bool)
        mask[1:3,1:3]=True
        self.assertTrue(audit.compare(mask,[0,0,.1,.16])['centered'])
        result=audit.compare(mask,[0,0,.3,.3])
        self.assertTrue(result['contact'])
        self.assertFalse(result['centered'])
        self.assertFalse(audit.compare(mask,None)['proposed'])

    def test_overlap_needs_distinct_heads_and_distinct_real_crops(self):
        corners=[[EMPTY]*3 for _ in range(4)]
        corners[0][0]=(.2,LEFT)
        corners[1][0]=(.2,LEFT)
        self.assertIsNone(overlap.hints(corners)['cross'])
        corners[1][2]=(.09,LEFT)
        found=overlap.hints(corners)
        self.assertEqual(found['cross'],LEFT)
        self.assertIsNone(found['pair_cross'])
        corners[1][1]=(.07,LEFT)
        self.assertEqual(overlap.hints(corners)['pair_cross'],LEFT)
        corners[1],corners[2]=corners[2],corners[1]
        self.assertIsNone(overlap.hints(corners)['cross'])
        with self.assertRaises(ValueError):
            overlap.hints(corners[1:])

    @unittest.skipUnless(os.getenv('GA_FIRE_AUS'), 'Requires the pinned Australian samples')
    def test_archived_scores_against_all_masks(self):
        root=Path(os.environ['GA_FIRE_AUS'])
        frozen=json.loads(trial.checked(root/trial.aus.HOME/'replay/report.json',REPORT))
        self.assertEqual(audit.evaluate(root,audit.SCORES),frozen)
        primary=frozen['groups']['main']['counts']['corners_primary']
        self.assertEqual(primary,{'proposed':18,'contact':0,'centered':0})
        self.assertEqual(frozen['groups']['au04']['counts']['corners_primary']['centered'],7)

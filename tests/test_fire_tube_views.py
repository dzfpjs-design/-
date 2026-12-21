"""Cross-date camera geometry does not certify future smoke-free regions."""
from importlib.util import find_spec
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless

from scripts import fire_tube_views as audit


def shot(t, dx=0.):
    return dict(file='a',event='b',second=0,control='c',attempted=2,
                matches=[dict(t=t,boxes=[[.1+dx,.2,.3+dx,.4]])])


class Geometry(TestCase):
    def test_scale_in_image_coordinates(self):
        box = [.25,.25,.5,.5]
        self.assertEqual(audit.project(box,[[1,0,256],[0,1,-176]]),[.5,0,.75,.25])
        self.assertEqual(audit.project(box,[[1,0,0],[0,1,0]]),box)
        self.assertTrue(audit.intersect(box,[box])['center'])
        self.assertFalse(audit.intersect(box,[[0,0,.1,.1]])['center'])

    def test_agreement_requires_the_same_exposure(self):
        self.assertEqual(audit.compare_fits([shot(0)],[shot(1)])['both'],0)
        self.assertEqual(audit.compare_fits([shot(0)],[shot(0,.002)])['both'],1)
        displaced = audit.compare_fits([shot(0)],[shot(0,.01)])
        self.assertEqual((displaced['disagreements'],displaced['both']),(1,0))
        with self.assertRaises(ValueError):
            audit.compare_fits([shot(0)],[dict(shot(0),event='other')])

    def test_empty_or_moved_labels_rejected(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder/'labels').mkdir()
            f = folder/'labels/test.txt'
            for raw in (b' ',b'1 .5 .5 .5 .5',b'0 0 .5 1 1'):
                f.write_bytes(raw)
                with self.assertRaises(ValueError):
                    audit.reference_boxes(folder,dict(file=f.name,sha256=audit.digest(raw)))
            with self.assertRaises(ValueError):
                audit.reference_boxes(folder,dict(file=f.name,sha256='wrong'))

    @skipUnless(find_spec('cv2') and find_spec('numpy'),'Specialist environment needed')
    def test_registration_rejects_poor_matches(self):
        import numpy as np
        rng = np.random.default_rng(919)
        desc = rng.integers(0,256,size=(70,32),dtype=np.uint8)
        cloud = rng.uniform([120,90],[805,580],size=(70,2)).astype(np.float32)
        self.assertIsNone(audit.align((cloud[:24],desc[:24]),(cloud,desc)))
        self.assertIsNone(audit.align((cloud,desc),(cloud+80,desc)))
        self.assertIsNone(audit.align((cloud/10,desc),(cloud/10+1,desc)))
        result = audit.align((cloud,desc),(cloud+1,desc))
        self.assertEqual(result['inliers'],70)
        self.assertLess(result['residual'],.001)

    @skipUnless(os.getenv('GA_TUBE_RESULT') and os.getenv('GA_TUBE_CONTROL'),'Local sources needed')
    def test_opened_development_files(self):
        folder = Path(os.environ['GA_TUBE_RESULT'])
        self.assertEqual(audit.analyze(folder,Path(os.environ['GA_TUBE_CONTROL'])),audit.POSITION)
        result = audit.confirm(folder)
        self.assertEqual((result['images'],result['either'],result['both']),(31,13,3))
        self.assertEqual((result['joint_pairs'],result['disagreements']),(66,0))

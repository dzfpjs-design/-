"""Verify aerial image integrity and keep automated segmentation apart from human truth."""
from importlib.util import find_spec
from datetime import datetime, timezone
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

READY = all(find_spec(name) for name in ('numpy','cv2','onnxruntime','PIL'))
if READY:
    import cv2
    import numpy as np
    from scripts import fire_aerial_boreal as data, fire_aerial_review as audit
    from scripts.fire_onset import read, fingerprint


@unittest.skipUnless(READY,'Requires smoke detector runtime')
class AerialTest(unittest.TestCase):
    def test_official_inventory_digest_mutation_and_replacement(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            file = root/data.SOURCE/'subset-C/test/images/c.jpg'
            file.parent.mkdir(parents=True)
            file.write_bytes(b'123')
            listing = {'images/test/c.jpg':[3,'sha256:'+fingerprint(b'123')]}
            self.assertEqual(data.original(root,listing,'c','images'),b'123')
            with self.assertRaises(ValueError):
                data.original(root,listing,'c','manual_masks')
            with self.assertRaises(ValueError):
                data.original(root,listing,'../images/c','images')
            file.write_bytes(b'124')
            with self.assertRaises(ValueError):
                data.original(root,listing,'c','images')
            (root/data.SOURCE/'metax-files-00000.json').write_text('{"results":[]}')
            with self.assertRaises(ValueError):
                data.catalog(root)

    def test_reference_must_be_binary_and_aligned(self):
        mask = np.zeros((10,16),dtype=np.uint8)
        mask[2:5,4:7] = 255
        raw = cv2.imencode('.png',mask)[1].tobytes()
        self.assertTrue(np.array_equal(audit.decode_mask(raw,[16,10]),mask))
        with self.assertRaises(ValueError):
            audit.decode_mask(raw,[10,16])
        mask[2,4] = 128
        with self.assertRaises(ValueError):
            audit.decode_mask(cv2.imencode('.png',mask)[1].tobytes(),[16,10])

    def test_center_and_rectangle_use_different_evidence(self):
        mask = np.zeros((10,10),dtype=np.uint8)
        mask[:3,:3] = mask[7:,7:] = 255
        record = audit.measure(mask,[0.,0.,1.,1.])
        self.assertFalse(record['center'])
        self.assertEqual((record['overlap'],record['coverage']),(1.,1.))
        small = audit.measure(mask,[0.,0.,.3,.3])
        self.assertTrue(small['center'])
        self.assertAlmostEqual(small['coverage'],.5)
        self.assertLess(small['overlap'],.5)
        self.assertFalse(audit.measure(mask,None)['fired'])
        with self.assertRaises(ValueError):
            audit.measure(mask,[0.,0.,5.,1.])

    def test_models_must_vote_on_the_same_location(self):
        near = [.1,.2,.3,.4]
        distant = [.6,.2,.9,.4]
        detections = dict(primary=(.9,near),secondary=(.7,distant),quokka=(.499,near),raccoon=(0.,None))
        data.validate(detections)
        self.assertIsNone(data.agreement(detections))
        detections['quokka'] = [.5,near]
        self.assertEqual(data.agreement(detections),near)
        detections['raccoon'] = [.51,None]
        with self.assertRaises(ValueError):
            data.validate(detections)
        detections['raccoon'] = [float('nan'),distant]
        with self.assertRaises(ValueError):
            data.validate(detections)

    def test_missing_and_invalid_seals_fail_before_read(self):
        for pin in (None,'','0'*63,'g'*64):
            with self.assertRaises(ValueError):
                list(data.verified(Path('.'),pin))
        with self.assertRaises(ValueError):
            audit.review(Path('.'),'predicted_masks')

    @unittest.skipUnless(os.getenv('GA_BOREAL_ROOT'),'Requires original pairs and prediction seal')
    def test_sealed_replay_is_complete(self):
        root = Path(os.environ['GA_BOREAL_ROOT']).resolve()
        stored = read(root/data.HOME/'sam_masks.json',
                      'a85d020d55483dca0835effa25545305bf638e071186bd99b7e7873d55b4f8e0')
        self.assertEqual(audit.review(root,'sam_masks'),stored)
        self.assertEqual(stored['mask_source'],'sam_masks')
        self.assertEqual(len(stored['rows']),40)
        self.assertEqual(stored['summary']['primary']['overlap'],34)
        self.assertEqual(stored['summary']['consensus']['overlap'],31)
        self.assertEqual(stored['summary']['quokka']['fired'],0)
        self.assertEqual(stored['summary']['raccoon']['fired'],0)

    @unittest.skipUnless(os.getenv('GA_BOREAL_RUNTIME'),'Requires original camera weights')
    def test_business_detector_matches_raw_replay_without_fixed_camera_history(self):
        root = Path(os.environ['GA_BOREAL_RUNTIME']).resolve()
        engine = data.SmokeDetector(os.environ['GA_SMOKE_PRIMARY_ONNX'],
                                    os.environ['GA_SMOKE_SECONDARY_ONNX'],
                                    primary_sha256=data.bench.PRIMARY,secondary_sha256=data.bench.SECONDARY)
        inv = data.catalog(root)
        alarms = 0
        for entry,row in data.verified(root,audit.FROZEN):
            # The images have no trustworthy acquisition clock. Never accumulate a fixed-view history.
            raw = data.original(root,inv,entry['name'],'images')
            output = engine.analyze(raw,captured_at=datetime(2000,1,1,tzinfo=timezone.utc),
                                    scope_id='offline',source_id=entry['key'],view_id='')
            for detector,score,box in (('primary','smoke_probability','box'),
                                       ('secondary','secondary_score','secondary_box')):
                p,location = row['detectors'][detector]
                self.assertAlmostEqual(output[score],p,places=6)
                self.assertEqual(output[box],location)
            self.assertEqual(output['alarm'],row['detectors']['primary'][0]>=data.CUTOFF)
            alarms += output['alarm']
        self.assertEqual(alarms,36)
        self.assertFalse(engine._history)

"""The two-frame comparison and supplementary clocks must stay offline."""
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless


@skipUnless(find_spec('cv2') and find_spec('numpy'), 'Needs the local vision runtime')
class Reference(TestCase):
    def test_motion_rejects_identical_images_no_texture_and_shifted_terrain(self):
        import numpy as np
        from scripts.fire_watch_alignment import stationary
        rng = np.random.default_rng(746)
        a = rng.integers(0,245,(540,960),dtype=np.uint8)
        self.assertTrue(stationary(a,a+2)[0])
        self.assertFalse(stationary(a,a.copy())[0])
        self.assertFalse(stationary(a,a[10:])[0])
        self.assertFalse(stationary(a,np.roll(a,5,axis=1))[0])
        self.assertFalse(stationary(a*0,a*0+2)[0])

    def test_alternate_schedule_is_not_an_additional_camera_or_event(self):
        from scripts.fire_watch_reference import digest,publish,totals
        with TemporaryDirectory() as folder:
            out = Path(folder)
            files = {}
            for tag in ('prior-camera','extra-camera'):
                rows = [dict(sha=str(i),edge='clip' if i else None,gap=gap,previous=True,
                             clear=True,alarm=True,changed=False,check=None)
                        for i,gap in enumerate([None,2000,2001])]
                path = out/(tag+'.json')
                publish(path,dict(rows=rows))
                files[tag] = digest(path.read_bytes())
            result = totals(out,files)
            self.assertEqual(result['distinct_images'],3)
            self.assertEqual(result['clips']['sequences'],1)
            self.assertEqual(result['clips']['alarm'],3)
            self.assertEqual(result['supplemental']['frames'],3)
            self.assertEqual(result['edges']['clip-short']['clear_ms'],2000)
            self.assertEqual(result['edges']['clip-gap']['clear_ms'],0)
            path.write_bytes(b'{}')
            with self.assertRaises(ValueError):
                totals(out,files)

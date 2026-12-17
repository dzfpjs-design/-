"""Source identity, clock, geometry and separation for offline supplementary data."""
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

READY=all(find_spec(n) for n in ('numpy','PIL'))
if READY:
    from scripts.fire_first_truth import converted, rows, verified, sha
    from scripts.fire_fresh_source import freeze


@unittest.skipUnless(READY,'Pillow and NumPy required')
class SupplementTests(unittest.TestCase):
    def test_coordinates_keep_source_resolution(self):
        mark={'case/120_+00000':[2048,256,2304,512]}
        self.assertEqual(converted('case/120_+00000',mark,set(),[3072,2048]),
                         [[2/3,1/8,3/4,1/4]])
        with self.assertRaises(ValueError):
            converted('case/120_+00000',mark,set(),[2048,1536])

    def test_no_implicit_label_from_adjacent_frame(self):
        key='case/120_+00000'
        mark={key:[10,20,40,100]}
        self.assertEqual(converted('case/180_+00060',mark,set(),[120,120]),[])
        self.assertEqual(converted(key,mark,{key},[120,120]),[])
        for bad in ([0,1,0,40],[-1,1,10,40],[1.5,2,8,9]):
            with self.assertRaises(ValueError):
                converted(key,{key:bad},set(),[120,120])

    def test_unique_camera_clock_and_original_identity(self):
        seq={t:dict(stamp=1000+t,name=f'{1000+t}_{t:+06d}.jpg') for t in range(-960,601,60)}
        files=[dict(group='cam',stamp=v['stamp'],path=sha(('cam/'+v['name']).encode())+'.jpg')
               for v in seq.values()]
        output=rows(seq,'cam',files[::-1])
        self.assertEqual([t for t,v,k in output],list(range(-960,601,60)))
        for invalid in (files[:26],files+[files[0]],
                        files[1:]+[dict(files[0],group='other')],
                        files[1:]+[dict(files[0],path=files[1]['path'])]):
            with self.assertRaises(ValueError):
                rows(seq,'cam',invalid)

    def test_freeze_prevents_retagging(self):
        with TemporaryDirectory() as folder:
            path=Path(folder)/'truth.json'
            freeze(path,{'source':'manual'})
            expected=sha(path.read_bytes())
            with self.assertRaises(ValueError):
                freeze(path,{'source':'prediction'})
            self.assertEqual(verified(path,expected),path.read_bytes())
            path.write_bytes(b'{}')
            with self.assertRaises(ValueError):
                verified(path,expected)

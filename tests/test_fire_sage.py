"""No external weights, network or GPU needed."""
import unittest
from importlib.util import find_spec

from scripts.fire_sage_onnx import fields, tensor

AVAILABLE = find_spec('numpy') and find_spec('PIL')
if AVAILABLE:
    import numpy as np
    from scripts.fire_sage import box, pair, select
    from scripts.fire_sage_score import contains_center, summary, verify


class FileGate(unittest.TestCase):
    def test_malformed_and_external(self):
        for data in (b'\x0a\x20a', b'\x80', b'\x00\x01', b'\x03'):
            with self.assertRaises(ValueError):
                fields(data)
        for data in (b'\x6a\x01x', b'\x70\x01'):
            with self.assertRaises(ValueError):
                tensor(data)


@unittest.skipUnless(AVAILABLE, 'Requires smoke model environment')
class Replays(unittest.TestCase):
    def setUp(self):
        self.now = dict(group='cam-25', site='cam', stamp=150, digest='a',
                        target=True, size=[256,256])
        self.old = dict(self.now, stamp=90, digest='b', target=False)

    def test_reference_time_orientation_and_identity(self):
        a,b = self.now,self.old
        for rejected in [dict(b,stamp=77),dict(b,stamp=103),dict(b,stamp=210),
                         dict(b,site='other'),dict(b,group='cam-24'),
                         dict(b,size=[1,1]),dict(b,digest='a')]:
            self.assertEqual(select([a,rejected],'france50'),[(a,None)])
        self.assertEqual(select([a,dict(b,stamp=89),b],'france50'),[(a,b)])
        with self.assertRaises(ValueError):
            select([b,a,b],'france50')

    def test_tensor_order_crop_and_boxes(self):
        image = np.zeros((1392,1856,3),dtype='uint8')
        image[352,0,0] = image[-1,-1,2] = 255
        x = pair(image,np.zeros_like(image))
        self.assertEqual(x.shape,(1,45,2,3,224,224))
        self.assertEqual(x.dtype,np.float64)
        self.assertEqual(x[0,0,0,:,0,0].tolist(),[1,-1,-1])
        self.assertEqual(x[0,-1,0,:,-1,-1].tolist(),[-1,-1,1])
        self.assertEqual(x[0,0,1,0,0,0],-1)
        self.assertEqual(box(44)[2:],[1,1])
        self.assertTrue(contains_center([box(0)],[0,.27,.1,.32]))
        self.assertFalse(contains_center([box(0)],[0,0,.1,.2]))

    def test_unavailable_is_separate(self):
        row = dict(group='cam-25', site='cam', stamp=150, day='date', key='a', previous=None,
                   dt=None, timing='missing', response=None, regions=[], peak=None, best=None)
        verify(row,self.now,None)
        self.assertEqual(summary([row])['eligible'],0)
        with self.assertRaises(ValueError):
            verify(dict(row,response=False),self.now,None)
        row.update(previous='b',dt=60,timing='exact',scores=[.9]*45,
                   response=False,peak=float(np.float32(.9)))
        verify(row,self.now,self.old)
        with self.assertRaises(ValueError):
            verify(dict(row,response=True),self.now,self.old)

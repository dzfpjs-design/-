"""Run in the PyTorch training environment, without loading archived data."""
import unittest
try:
    import torch
    import numpy as np
    import cv2
except ImportError as err:
    raise unittest.SkipTest('Requires the offline detector training environment') from err

from scripts.fire_pair_train import choose
from scripts.fire_pair_model import PlumeNet, best, loss, prepare, read_pair


class Learning(unittest.TestCase):
    def test_foreground_and_negative_gradients(self):
        torch.manual_seed(41)
        torch.set_num_threads(2)
        model=PlumeNet()
        images=torch.randint(0,256,(2,128,128,6),dtype=torch.uint8)
        x=prepare(images).contiguous()
        self.assertEqual(x.shape,(2,6,128,128))
        y=model(x)
        labels=torch.tensor([[1.,.24,.35,.13,.15],[0.,0.,0.,0.,0.]])
        v=loss(y,labels)
        v.backward()
        self.assertTrue(torch.isfinite(v))
        for head in (model.center,model.shape):
            grad=head[-1].weight.grad
            self.assertTrue(torch.isfinite(grad).all() and grad.abs().sum()>0)
        self.assertTrue(torch.isfinite(loss(y,labels*0.)))

    def test_center_decode_and_numeric_rejection(self):
        logits=torch.zeros(1,5,16,16)
        logits[0,0,4,7]=2
        found=next(best(logits))
        self.assertAlmostEqual(found['box'][0],4.5/16)
        self.assertAlmostEqual(found['box'][1],1.5/16)
        logits[0,3,4,7]=float('nan')
        with self.assertRaises(ValueError):
            next(best(logits))

    def test_bad_reference_not_used(self):
        a=dict(stamp=300,digest='first',size=[16,16],file='a/frame')
        for b in [dict(a,stamp=0),dict(a,stamp=299,digest='other'),
                  dict(a,stamp=0,digest='new',file='b/frame')]:
            with self.assertRaises(ValueError):
                read_pair(None,dict(current=a,reference=b))

    def test_calibration_excludes_missed_annotations(self):
        box=[.1,.1,.2,.2]
        rows=[dict(t=-60,box=None),dict(t=0,box=box),dict(t=180,box=None)]
        guesses=[dict(score=x,box=box) for x in [.31,.4,.9]]
        value,cutoff=choose(rows,guesses)
        self.assertAlmostEqual(cutoff,.32)
        self.assertAlmostEqual(value,1.5)

    def test_compensated_shift_vs_new_signal(self):
        from scripts.fire_pair_change import change
        ref=np.random.default_rng(40).integers(12,180,(192,320),dtype=np.uint8)
        current=np.roll(ref,(1,-2),axis=(0,1))+10
        box=[.4,.4,.6,.6]
        self.assertEqual(change(current,ref,box)['signal'],0.)
        current[80:112,130:190]+=40
        self.assertGreater(change(current,ref,box)['signal'],30.)
        self.assertIsNone(change(ref[:8,:8],ref[:8,:8],box))

    def test_difference_only_and_preserving_main_alarm(self):
        from scripts.fire_pair_motion import MotionNet, consensus
        from scripts.fire_pair_change import rescore
        torch.set_num_threads(2)
        model=MotionNet().eval()
        with torch.inference_mode():
            sample=torch.rand(2,6,64,64)
            sample[1,3:]=sample[0,3:]
            output=model(sample)
            self.assertTrue(torch.allclose(output[0],output[1],atol=1e-5))
        rows=[dict(current=dict(digest='one'))]
        alarm=[.1,.15,.2,.3]
        base=[dict(key='one',dual=alarm)]
        guess=[dict(key='one',box=[.7,.7,.8,.8],score=.8)]
        self.assertEqual(consensus(rows,base,guess,guess,.3,.4)['joint'],[alarm])
        records=rescore(rows,base,[None],.8)
        self.assertTrue(all(box==alarm for box in records[0].values()))

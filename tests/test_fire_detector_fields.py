"""Offline camera geometry, causal input, thresholds and temporal diagnostics."""
import unittest

try:
    import numpy as np
    import torch
    from scripts.fire_detector_audit import first_rank,recurrence
    from scripts.fire_detector_grid import CELLS,EDGES,grid
    from scripts.fire_detector_fields import H,W,WIDTH,references,join,fields
    from scripts.fire_detector_rank import CentreNet,decode,loss
    from scripts.fire_detector_score import decide
except ModuleNotFoundError as exc:
    if exc.name not in ('cv2','torch','numpy'):
        raise
    raise unittest.SkipTest('Requires the isolated vision environment') from exc


class DetectorFields(unittest.TestCase):
    def test_raw_grid_is_checked_before_remap(self):
        values = np.zeros((1,5,CELLS[0]),np.float32)
        self.assertEqual(grid(values,EDGES[0]).shape,(CELLS[0],5))
        with self.assertRaises(ValueError):
            grid(values,EDGES[1])
        for bad in (-.1,1.1,np.nan):
            values[0,4,0] = bad
            with self.assertRaises(ValueError):
                grid(values,EDGES[0])

    def test_rank_unpads_odd_source_and_uses_end_of_ties(self):
        # 1000x501 -> 1280x641 with 319 rows padded above.
        raw = np.asarray([[10,10,5,5,.9],[640,639.5,640,320.5,.6],[2,2,2,2,.6]],np.float32)
        box = [.25,.25,.75,.75]
        self.assertEqual(first_rank(raw,1280,(1000,501),box),3)
        self.assertIsNone(first_rank(raw[:1],1280,(1000,501),box))

    def test_no_future_wrong_camera_or_incompatible_size(self):
        def item(n,g='east',w=720):
            return dict(watch=n,stamp=n,group=g,size=[w,540])
        rows = [item(500),item(450,'west'),item(460,w=800),item(481),item(480),
                item(510),item(20),item(19)]
        self.assertEqual(references(rows)[0],[6,4])
        self.assertEqual(len(references([item(30*i) for i in range(20)])[-1]),6)

    def test_deltas_keep_every_detector_head(self):
        image = fields(np.zeros((sum(CELLS),5),np.float32),(1920,1080))
        self.assertEqual(image.shape,(6,H,W,5))
        image[...,0] = 2.
        single = join(image,[]).reshape(6,WIDTH,H,W)
        self.assertFalse(single[:,5:].any())
        a = image[...,0]
        both = join(image,[a+1,a-1]).reshape(6,WIDTH,H,W)
        np.testing.assert_array_equal(both[:,:,5,5][:,5:],[[1.,0.,-1.]]*6)

    def test_single_frame_control_masks_all_history(self):
        x = torch.zeros(1,6*WIDTH,H,W)
        y = x.clone()
        y.view(1,6,WIDTH,H,W)[:,:,5:] = 1
        torch.set_num_threads(2)
        with torch.no_grad():
            net = CentreNet('current')
            self.assertTrue(torch.equal(net(x),net(y)))
            net = CentreNet('history')
            self.assertFalse(torch.equal(net(x),net(y)))

    def test_decode_and_loss_at_border(self):
        outputs = torch.zeros((2,5,H,W),requires_grad=True)
        loss(outputs,torch.tensor([[.01,.01,-1.,-1.]])).backward()
        self.assertTrue(torch.isfinite(outputs.grad).all())
        box = decode(outputs[0].detach().numpy())['box']
        self.assertEqual(box[:2],[0.,0.])
        self.assertGreater(box[3],0)

    def test_no_interference_with_existing_cues_or_alarms(self):
        box = [.1,.1,.2,.2]
        base = dict(watch='a',digest='s',good=True,weak=False,alarm=False,follow=False,cue=None)
        pred = dict(watch='a',digest='s',history=dict(score=.4,box=box))
        with self.assertRaises(ValueError):
            decide(base,dict(pred,digest='other'),{'history':.3})
        self.assertIsNone(decide(base,pred,{'history':.4})['history']['extra'])
        self.assertTrue(decide(base,pred,{'history':.3})['history']['extra'])
        for change in (dict(alarm=True),dict(follow=True),dict(good=False),dict(cue=box)):
            self.assertIsNone(decide({**base,**change},pred,{'history':.3})['history']['extra'])

    def test_repetition_alone_does_not_exclude_a_true_location(self):
        box = [.3,.3,.45,.45]
        result = recurrence([('a',12,box,None),('a',492,box,box),('b',24,box,None),('a',973,box,None)])
        self.assertEqual(result,dict(hit=1,repeat_hit=1,other=3,repeat_other=0))

"""Native plume regression, separation of fit and selection, and sealed replay."""
from collections import Counter
from importlib.util import find_spec
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

READY = all(find_spec(k) for k in ('torch','numpy','cv2','PIL'))
if READY:
    import numpy as np
    import torch
    from scripts import fire_sprout_net as net, fire_sprout_train as train
    from scripts import fire_sprout_select as select, fire_sprout_replay as replay
    from scripts.fire_onset import read

BOX = [.25,.25,.375,.375]
UNIT = [0.,0.,1.,1.]
PIN = 'aa4bf284a8063c8ea55a456e1d1919501a9f69ed1a2ff5bffcde23951e39115e'


def region(kind, score=0., rect=UNIT):
    return dict(kind=kind,score=score,rect=rect)


@unittest.skipUnless(READY,'Requires the local vision environment')
class PlumeNetwork(unittest.TestCase):
    def test_current_and_past_changes_ignore_uniform_brightness_drift(self):
        frame = torch.tensor([145,125,115,100],dtype=torch.uint8).reshape(1,4,1,1)
        layers = net.channels(frame.expand(1,4,12,12))
        self.assertEqual(tuple(layers.shape),(1,7,12,12))
        self.assertGreater(float(layers[0,0,0,0]),0.)
        self.assertEqual(torch.count_nonzero(layers[:,1:]).item(),0)

    def test_local_offsets_and_log_sizes_recover_original_coordinates(self):
        out = np.zeros((2,5,4,8),np.float32)
        out[0,:,1,3] = [4.,.25,-.25,0.,np.log(2)]
        out[1,:,3,7] = [6.,2.,-2.,0.,0.]
        first, second = net.decode(out)
        np.testing.assert_allclose(first,[4.,.4875,.275,.2,.4],atol=1e-6)
        np.testing.assert_allclose(second,[6.,1.0375,.775,.2,.2],atol=1e-6)
        rect = [.125,.375,.5,.25]
        mapped = net.location(rect,first)
        np.testing.assert_allclose(mapped,[.31875,.39375,.41875,.49375],atol=1e-6)
        np.testing.assert_allclose(train.target(mapped,rect),first[1:],atol=1e-6)

    def test_clipping_and_unusable_extents(self):
        self.assertEqual(net.location([-.5,-.5,1.,1.],[9,.5,.5,.5,.5]),[0.,0.,.25,.25])
        self.assertIsNone(net.location([1.,0.,1.,1.],[1,.5,.5,.5,.5]))
        self.assertIsNone(train.target([0.,0.,.1,.1],UNIT))
        self.assertIsNone(train.target(UNIT,UNIT))
        with self.assertRaises(ValueError):
            net.decode(np.full((1,5,4,4),np.nan))

    def test_finite_loss_and_gradients_on_tiny_and_background_patches(self):
        targets = torch.tensor([[.2,.76,.005,.01],[.5,.5,.32,.15],[0.,0.,0.,0.]])
        out = torch.zeros((3,5,24,24),requires_grad=True)
        loss = net.objective(out,targets)
        self.assertTrue(torch.isfinite(loss).item())
        loss.backward()
        self.assertTrue(torch.isfinite(out.grad).all().item())
        self.assertGreater(out.grad[:2,1:].abs().sum().item(),0.)
        self.assertEqual(out.grad[2,1:].abs().sum().item(),0.)
        self.assertGreater(out.grad[2,0].sum().item(),0.)


@unittest.skipUnless(READY,'Requires the local vision environment')
class FitAndSelection(unittest.TestCase):
    def test_holdout_dates_do_not_train_or_shift_the_pixel_cursor(self):
        def tag(key,site,day,t=0,box=BOX):
            return dict(digest=key,site=site,event=day,stamp=1000+t,t=t,box=box)
        tags = [tag('same_day','east',1),tag('held',train.data.native.HOLD[0],1),
                tag('uncertain','west',2,-299,None),tag('control','west',2,-300,None),
                tag('positive','west',2)]
        rows = [dict(key=r['digest'],regions=[region('change')]) for r in tags]
        with patch.object(train.data.clips.maps,'manifest',return_value=tags), \
                patch.object(train.data,'read_batches',return_value=[(rows,np.arange(5))]):
            result = list(train.samples(None,None,'train'))
            self.assertEqual([(z,t['digest'],p.item()) for z,t,_,p in result],
                             [('calibration','held',1),('train','control',3),('train','positive',4)])
            rows[1]['regions'][0]['kind'] = 'label'
            with self.assertRaises(ValueError):
                list(train.samples(None,None,'train'))

    def test_replay_and_reference_regions_are_never_fit_or_selection_inputs(self):
        for part in replay.REPLAY:
            with self.assertRaises(ValueError):
                list(train.samples(None,None,part))
        with self.assertRaises(ValueError):
            select.best(dict(regions=[region('label')]),[[9.,.5,.5,.1,.1]])
        with self.assertRaises(ValueError):
            select.best(dict(regions=[region('change')]),[])

    def test_detector_support_is_local_to_its_proposal(self):
        row = dict(regions=[region('detector',.99),region('change',10.)])
        detections = [[.1,.79,.5,.1,.1],[.2,.5,.5,.2,.2]]
        isolated = select.best(row,detections)
        self.assertEqual(isolated['guided'],isolated['change_only'])
        self.assertEqual(isolated['detector_only']['value'],.1)
        detections[0][1] = .5
        aligned = select.best(row,detections)
        self.assertEqual(aligned['guided'],aligned['detector_only'])
        self.assertEqual(aligned['local'],isolated['local'])

    def test_strict_and_review_cutoffs_count_missing_and_tied_responses(self):
        def scores(value):
            return {k:dict(value=value,box=BOX) if value is not None else None for k in select.METHODS}
        cases = [({},scores(v)) for v in (5,4,4,3,None)]
        for t,v in [(60,5),(61,6),(0,None)]:
            cases.append((dict(box=BOX,t=t,size=[384,384]),scores(v)))
        settings = select.threshold(cases)
        quiet = settings['guided_quiet']
        review = settings['guided_review']
        self.assertEqual((quiet['threshold'],quiet['background'],quiet['all_hits'],quiet['early']),(5,0,1,0))
        self.assertEqual((review['threshold'],review['background'],review['early'],review['small']),(4,1,1,1))
        self.assertEqual((review['controls'],review['marked'],review['first']),(5,3,2))
        result = replay.predictions(scores(5),settings)
        self.assertIsNone(result['guided_quiet_wide'])
        self.assertEqual(result['guided_review'],BOX)
        self.assertEqual(result['guided_review_wide'],[.1875,.1875,.4375,.4375])
        with self.assertRaises(ValueError):
            select.threshold(cases[:2])


@unittest.skipUnless(READY,'Requires the local vision environment')
class FrozenReplay(unittest.TestCase):
    def test_checkpoint_digest_is_checked_before_deserialization(self):
        with TemporaryDirectory() as d:
            folder = Path(d)
            sha = 'a'*64
            digest = train.data.seal(folder/'round-6.json',dict(protocol='p',epoch=6,sha=sha))
            (folder/(sha+'.pt')).write_bytes(b'corrupt')
            with patch.object(torch,'load') as load:
                with self.assertRaises(ValueError):
                    train.restore(folder,6,'p',digest)
                load.assert_not_called()

    def test_repeated_exposures_and_missing_frames(self):
        settings = {k:dict(method='guided',threshold=0.) for k in ('guided_quiet','guided_review')}
        row = dict(key='a',state='unstable',scores={'guided':None})
        states, output = Counter(), {}
        replay.gather([row],output,states,settings)
        self.assertEqual(states,{'unstable':1})
        self.assertTrue(all(v is None for v in output['a'].values()))
        with self.assertRaises(ValueError):
            replay.gather([row],output,states,settings)
        self.assertEqual(states,{'unstable':1})

    def test_unauthorized_change_to_predictions_is_rejected(self):
        with TemporaryDirectory() as d:
            root = Path(d)
            folder = root/train.data.HOME/'replay'
            train.data.seal(folder/'predictions.json',{'predictions':{}})
            for bad in ('',None,'x'*64,PIN):
                with self.assertRaises(ValueError):
                    replay.verify(root,bad)

    @unittest.skipUnless(os.getenv('GA_SPROUT_ROOT'),'Private archived predictions required')
    def test_archived_predictions_match_sealed_policy_and_state_counts(self):
        root = Path(os.environ['GA_SPROUT_ROOT']).resolve()
        predictions,states = replay.verify(root,PIN)
        self.assertEqual(len(predictions),12685)
        self.assertEqual(states,{'history':319,'ok':11872,'unstable':494})
        saved = read(root/train.data.HOME/'replay/assessment.json')
        self.assertEqual((saved['predictions'],saved['states'],saved['primary']),(PIN,states,select.PRIMARY))

"""Local vision branch. These tests do not request a remote model."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
import unittest

try:
    import numpy as np
    import cv2
    import torch
    import scipy
except ImportError as exc:
    raise unittest.SkipTest('Requires the offline research environment') from exc

from scripts.fire_fine_data import align,patch,references,WIDTH,HEIGHT
from scripts.fire_fine_external import choose
from scripts.fire_fine_predict import candidates
from scripts.fire_fine_score import outcomes
from scripts.fire_fine_train import prepare
from scripts.fire_vision_cache import H,W,SIDE,stitch,tiles,load_chunk
from scripts.fire_vision_train import objective,regions
from scripts.fire_vision_predict import decide
from scripts.fire_vision_compare import combine,compare,POLICIES


GOOD=[.15,.2,.25,.36]
WRONG=[.6,.7,.8,.75]


class FineSmoke(TestCase):
    def test_five_ten_only_and_no_future(self):
        frames=[dict(group='north',stamp=k*300,size=[10,10],digest=str(k)) for k in range(3)]
        self.assertEqual(references(frames),{0:[],300:[0],600:[300,0]})
        for change in (dict(size=[20,20]),dict(digest='0'),dict(stamp=381)):
            r=references([frames[0],dict(frames[1],**change),frames[2]])
            self.assertLess(len(r[600]),2)
        with self.assertRaises(ValueError):
            references(frames[::-1])
        with self.assertRaises(ValueError):
            references(frames+[dict(frames[0],group='different')])

    def test_registration_and_lost_view(self):
        a=np.random.default_rng(6).integers(0,255,(500,700),dtype=np.uint8)
        np.testing.assert_allclose(align(np.roll(a,(3,-2),(0,1)),a),[-4.,6.],atol=.2)
        self.assertIsNone(align(np.zeros_like(a),np.zeros_like(a)))
        self.assertIsNone(align(a[:,10:],a))

    def test_crop_and_unstable_change_attenuation(self):
        frame=np.zeros((HEIGHT,WIDTH,9),np.uint8)
        data,labels=patch(frame,GOOD,np.random.default_rng(7),400)
        self.assertEqual(data.shape,(320,320,9))
        self.assertTrue(np.all((labels[1:]>=0)&(labels[1:]<=1)))
        inp=np.full((2,10,10,9),90,np.uint8)
        inp[0,:,:,3:]=50
        inp[1,:,:,3:6]=50
        x=prepare(inp,'cpu')
        self.assertGreater(float(x[0,4,0,0]),float(x[1,4,0,0]))

    def test_history_selection_never_uses_reference_truth(self):
        seq=[(0,'a',False),(310,'b',False),(297,'c',True),(540,'minute',False),(600,'z',True)]
        t={('west','2024-06-01','train'):seq}
        self.assertEqual(choose(t,set())[0]['images'],[[600,'z'],[297,'c'],[0,'a'],[540,'minute']])
        self.assertEqual(choose(t,{'2024-06-01'}),[])

    def test_agreement_not_duplicate_peaks(self):
        a=[.8,*GOOD]
        picks=candidates([[a,a],[a],[]])
        self.assertEqual(picks[0]['votes'],2)
        self.assertGreater(candidates([[a],[a],[a]])[0]['score'],picks[0]['score'])
        with self.assertRaises(ValueError):
            candidates([[a],[]])

    def test_previous_alert_never_overwritten(self):
        chosen=dict(box=GOOD,score=.7)
        self.assertIsNone(outcomes(chosen,.7,None)['combined'])
        self.assertEqual(outcomes(chosen,.5,WRONG)['combined'],WRONG)
        signals=combine(WRONG,GOOD,GOOD)
        self.assertIsNone(signals['corroborated'])
        self.assertEqual(signals['augmented'],WRONG)
        self.assertEqual(signals['paired'],WRONG)


class FrozenVision(TestCase):
    def test_stitch_coordinates_survive_internal_tile_edges(self):
        idx=np.arange(H*W,dtype=np.float32).reshape(H,W,1)
        enlarged=np.repeat(np.repeat(idx,14,axis=0),14,axis=1)
        z=tiles(enlarged)[:,::14,::14]
        grid=stitch(torch.from_numpy(z.reshape(1,6,SIDE*SIDE,1)))
        np.testing.assert_equal(grid.numpy()[0],idx)
        with self.assertRaises(ValueError):
            stitch(torch.zeros(1,5,SIDE*SIDE,1))

    def test_cache_rejects_damaged_block(self):
        with TemporaryDirectory() as tmp:
            file=Path(tmp)/'0.npy'
            file.write_bytes(b'damaged')
            file.with_suffix('.json').write_text('{"keys":["a"],"sha256":"wrong"}')
            with self.assertRaises(ValueError):
                load_chunk(file,['a'])

    def test_finite_loss_and_valid_box(self):
        x=torch.zeros(2,5,H,W,requires_grad=True)
        truth=torch.tensor([GOOD,[0.,0.,0.,0.]])
        loss=objective(x,truth)
        loss.backward()
        self.assertTrue(torch.isfinite(x.grad).all())
        raw=np.zeros((5,H,W),np.float32)
        raw[0,10,15]=8.
        p=regions(raw)[0]
        center=(p['box'][0]+p['box'][2])/2
        self.assertAlmostEqual(center,15.5/W)
        raw[0,10,15]=np.nan
        with self.assertRaises(ValueError):
            regions(raw)

    def test_adjacent_temporal_supported_only_at_second_frame(self):
        cfg=dict(single=.8,paired=.6)
        def row(key,t,box):
            return dict(key=key,group='north',stamp=t,items=[dict(score=.7,box=box)])
        first=row('a',0,GOOD)
        second=row('b',60,GOOD)
        a,b=decide([second,first],cfg,True)
        self.assertIsNone(a['paired'])
        self.assertEqual(b['paired'],GOOD)
        self.assertEqual(b['previous'],'a')
        for last in (row('b',75,GOOD),row('b',63,WRONG),dict(second,group='other')):
            self.assertTrue(all(x['paired'] is None for x in decide([first,last],cfg,True)))
        self.assertTrue(all(x['paired'] is None for x in decide([first,second],cfg,False)))
        with self.assertRaises(ValueError):
            decide([first,first],cfg,True)

    def test_abstention_and_large_tile_are_not_correct_localizations(self):
        base={k:None for k in POLICIES}
        rows=[dict(base,group='g',pre=False,gt=[GOOD],sage=[0,0,1,1],dual=GOOD),
              dict(base,group='g',pre=False,gt=[GOOD],dual=GOOD),
              dict(base,group='h',pre=False,gt=[WRONG]),
              dict(base,group='h',pre=True,gt=[],dual=WRONG)]
        result=compare(rows)
        self.assertEqual(result['groups'],2)
        self.assertEqual(result['dual']['hit'],1)
        self.assertEqual(result['dual']['hit_frames'],2)
        self.assertEqual(result['dual']['before'],1)
        self.assertEqual(result['sage']['covered'],1)
        self.assertEqual(result['sage']['hit'],0)

class PriorityTests(TestCase):
    def test_holdout_strict_date_gap(self):
        from scripts.fire_vision_priority import split
        rows=[dict(site=s,day=t,smoke=v) for s,t,v in
              [('a',10,1),('a',30,0),('b',9,1),('c',30,0),('d',31,1),('e',7,0),('e',32,1)]]
        self.assertEqual(split(rows,'a'),([5,6],[0,1]))
        with self.assertRaises(ValueError):
            split(rows[:-1],'a')

    def test_held_labels_cannot_change_own_score(self):
        from scripts.fire_vision_priority import predict
        rows=[dict(key=str(i),site=str(i//2),day=i*6,smoke=i%2==0,
                   descriptor=np.array([float(i%2),i/8])) for i in range(8)]
        _,a=predict(rows)
        rows[0]['smoke']=False
        _,b=predict(rows)
        self.assertEqual(a[0]['score'],b[0]['score'])
        self.assertEqual(a[1]['score'],b[1]['score'])
        self.assertEqual(len(b),len(rows))
        with self.assertRaises(ValueError):
            predict(rows+rows[:1])

    def test_repeated_values_and_most_delayed_positive(self):
        from scripts.fire_vision_priority import stats
        values=[dict(key=k,score=.7,smoke=k in 'ad',located=k=='a') for k in 'dcba']
        m=stats(values,'score')
        self.assertEqual((m['positive'],m['auc'],m['top_half'],m['last_positive']),(2,.5,1,4))
        self.assertEqual(m['top_half_located'],1)

    def test_descriptor_not_image_identity(self):
        from scripts.fire_vision_priority import descriptor
        z=np.ones((8,8,6))
        a=descriptor(z,[.999,.999,1.,1.],.8)
        self.assertTrue(np.isfinite(a).all())
        np.testing.assert_allclose(a,descriptor(z*2,[.999,.999,1.,1.],.8))
        with self.assertRaises(ValueError):
            descriptor(z,[.7,.6,.2,.8],.5)

    def test_matched_controls_cannot_convert_silence_to_success(self):
        from scripts.fire_priority_result import paired
        a=dict(group='a',view='west',smoke=True,trigger=False,raw=.3,score=None,other_station=None)
        b=dict(a,smoke=False,raw=.1)
        summary=paired([a,b])
        self.assertEqual(summary['comparison']['raw']['tied'],1)
        q=paired([a,dict(b,trigger=True,raw=.5,score=.3,other_station=.3)])
        self.assertEqual(q['comparison']['score']['lost'],1)
        with self.assertRaises(ValueError):
            paired([a,dict(b,view='east')])
        with self.assertRaises(ValueError):
            paired([a,a])

    def test_inactive_detector_has_no_false_alarm_estimate(self):
        from scripts.fire_vision_compare import support
        rows=[dict({k:None for k in POLICIES},group='west',pre=True,gt=[],t=None,
                   eligible=False,dual=WRONG)]
        record=support(rows)
        self.assertIsNone(record['sage']['metrics'])
        self.assertIsNone(record['fine']['metrics'])
        self.assertIsNone(record['paired']['metrics'])
        self.assertEqual(record['dual']['metrics']['before'],1)

    def test_inset_limits_and_unchanged_center(self):
        from scripts.fire_priority_focus import inset,learn
        data=[dict(gt=[[.1,.1,.3,.3]],vision=[0,0,.4,.4])]*40
        model=learn(data)
        np.testing.assert_allclose(inset([0,0,.4,.4],model['factors']),[.1,.1,.3,.3])
        self.assertIsNone(inset(None,model['factors']))
        with self.assertRaises(ValueError):
            learn(data[:10])
        with self.assertRaises(ValueError):
            inset(GOOD,[1.5,.2])

"""Boundaries of the offline multi-camera smoke localization comparison."""
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase,skipUnless
from unittest.mock import patch

READY = all(find_spec(m) for m in ('cv2','numpy'))
if READY:
    import numpy as np
    from scripts import fire_ring as model,fire_ring_compare as scoring,fire_ring_replay as replay


@skipUnless(READY,'Needs the local vision runtime')
class RingTest(TestCase):
    def test_observation_history_excludes_duplicates_repeated_bytes_and_other_geometry(self):
        def frame(stamp,digest,w=80):
            return model.Scene(stamp,digest,np.zeros((60,w),np.uint8),None)
        now = frame(700,'now')
        candidates = [frame(640,'now'),frame(625,'prior'),frame(520,'prior'),frame(400,'different',90),
                      frame(280,'old'),frame(160,'older'),frame(40,'oldest')]
        self.assertEqual([s.stamp for s in model.earlier(now,candidates)],[625,280,160,40])
        with self.assertRaises(ValueError):
            model.earlier(now,candidates+[frame(701,'future')])
        self.assertEqual(model.score_frame(now,candidates[:4]),('history',[],None))

    def test_camera_and_chunk_isolation_does_not_consult_a_future_sample(self):
        rows=[dict(group=name,stamp=60*i) for i in range(120) for name in ('A','B')]
        groups=list(replay.chunks(rows))
        self.assertEqual(len(groups),4)
        for warm,block in groups:
            self.assertEqual(len({rows[i]['group'] for i in warm+block}),1)
            self.assertTrue(all(rows[i]['stamp']<rows[block[0]]['stamp'] for i in warm))
            self.assertTrue(all(rows[block[0]]['stamp']-rows[i]['stamp']<=713 for i in warm))
        self.assertEqual(sorted(i for warm,block in groups for i in block),list(range(len(rows))))
        with self.assertRaises(ValueError):
            list(replay.chunks(rows+rows[:1]))

    def test_center_does_not_fit_itself_or_change_the_exterior(self):
        rng = np.random.default_rng(210)
        original = rng.uniform(40,180,(3,81,5)).astype(np.float32)
        original[:,:,0] = original[:,:,1:].mean(2)+4
        shell = np.arange(81)>=20
        residual,scale = model.surround(original,shell)
        changed = original.copy()
        changed[:,~shell,0] += 30
        after,rescaled = model.surround(changed,shell)
        np.testing.assert_allclose(after[:,shell],residual[:,shell],atol=1e-5)
        np.testing.assert_allclose(rescaled,scale)
        np.testing.assert_allclose(after[:,~shell]-residual[:,~shell],30,atol=2e-5)

    def test_energy_detects_mixed_bright_and_dark_when_signed_mean_is_zero(self):
        ref = np.full((90,90),100,np.float32)
        delta = np.zeros_like(ref)
        delta[40:50,40:45] = -12
        delta[40:50,45:50] = 12
        self.assertEqual(float(delta.mean()),0.)
        maps=(ref,delta,ref**2,ref*delta,delta**2,np.zeros_like(ref))
        ratio,inside,outer,_,_ = model.innovation(maps,11,45)
        self.assertGreater(ratio[45,45],5)
        self.assertGreater(inside[45,45],10)
        self.assertLess(outer[45,45],.05)
        self.assertEqual(ratio[10,10],0)

    def test_no_reference_or_failed_registration_never_produces_a_box(self):
        scenes=[model.Scene(i*60,str(i),np.full((100,100),20,np.uint8),None) for i in range(13)]
        self.assertEqual(model.score_frame(scenes[-1],scenes[:-1]),('alignment',[],None))

    def test_positional_information_cannot_leak_into_predictors(self):
        values=np.full((2,model.FIELDS),1.,np.float32)
        values[:,27]=[0,1]
        changed=values.copy()
        changed[:,:4]=.1
        for arm in replay.ARMS:
            np.testing.assert_array_equal(replay.features(values,arm),replay.features(changed,arm))
        values[0,25]=10
        self.assertEqual(list(replay.choose(values,'balanced')[:,27]),[1])
        self.assertEqual(list(replay.choose(values,'light')[:,27]),[0])

    def test_no_arming_on_equal_threshold_quality_loss_or_prior_alert(self):
        base=dict(good=True,cue=None,follow=False,alarm=False)
        prediction=dict(score=.75,box=[.2,.3,.4,.5])
        self.assertEqual(scoring.extra(base,prediction,.6),prediction['box'])
        self.assertIsNone(scoring.extra(base,prediction,.75))
        for flag in (dict(good=False),dict(cue=[0,0,.1,.2]),dict(follow=True),dict(alarm=True)):
            self.assertIsNone(scoring.extra({**base,**flag},prediction,.6))

    def test_conservative_background_cutoff_excludes_later_views_even_if_unlabeled(self):
        labels=[dict(event='day',stamp=at,t=offset,box=box) for at,offset,box in
                [(200,0,True),(400,-400,False),(0,-800,False),(-100,-900,False),(-400,-1200,True)]]
        self.assertEqual(replay.background(labels),{3})

    def test_similar_incident_labels_never_share_the_first_visible_smoke_clock(self):
        def entry(group,stamp,alarm):
            return dict(labeled=True,group=group,event='20190529',stamp=stamp,alarm=alarm,
                        existing=False,combined=False)
        reports=scoring.first_alarm([entry('94Fire om',0,False),entry('94Fire lp',90,False),
                                     entry('94Fire lp',150,True),entry('94Fire om',240,True)])
        self.assertEqual([reports[g]['alarm'] for g in ('94Fire om','94Fire lp')],[240,60])
        self.assertNotIn('20190529',reports)

    def test_each_checkpoint_is_reverified_before_resume(self):
        data={'watch':'a'*64,'stamp':20,'group':'north'}
        with TemporaryDirectory() as tmp:
            target = Path(tmp)
            frames = {k:(target,[data]) for k in ('train','valid','timeline','days')}
            row = dict(i=0,watch=data['watch'],state='history',points=[],ms=0.,refs=[])
            with patch.object(replay,'process',return_value=[row]) as compute:
                replay.extract(frames,target,1)
                replay.extract(frames,target,1)
                self.assertEqual(compute.call_count,4)
                chunk=target/'samples/train-000.z'
                chunk.write_bytes(b'damaged')
                with self.assertRaises(ValueError):
                    replay.extract(frames,target,1)

"""Offline vision environment. No weights, database, camera access or network required."""
from datetime import datetime,timedelta,timezone
import unittest

try:
    import numpy as np
    import torch
    from scripts.fire_mountain_weather import weather
    from scripts.fire_ridge_fit import assess, pools
    from scripts.fire_ridge_model import adjust,targets,PatchNet,predict,matched
    from scripts.fire_ridge_proposals import COUNT,proposals
    from scripts.fire_ridge_score import decisions,workload,compare
    from scripts.fire_ridge_views import SIDE,reference,points,patches,pick,augment,observe
except ModuleNotFoundError as exc:
    if exc.name not in ('cv2','torch','numpy'):
        raise
    raise unittest.SkipTest('Use the isolated local vision environment') from exc


class RidgeTests(unittest.TestCase):
    def test_same_camera_strictly_prior_and_distinct(self):
        def img(stamp, sha, group='west'):
            return (dict(stamp=stamp,group=group,watch=sha),)
        now = img(400,'current')[0]
        a,b = img(340,'a'),img(100,'b')
        self.assertEqual(reference(now,[a,b]),[a,b])
        for row in (img(460,'x'), img(100,'x','east'),img(100,'current'),img(100,'a'),img(-40,'x')):
            self.assertEqual(reference(now,[a,row]),[])

    def test_raw_rank_matches_odd_letterbox_and_rejects_missing_scores(self):
        tensor = np.zeros((1,5,COUNT+2),np.float32)
        tensor[0,:,1] = [300,362,120,48,.9]
        tensor[0,:,0] = [350,100,30,40,.7]
        result = proposals(tensor,(720,1280,3),1280)
        self.assertTrue(np.allclose(result[0],[240/1280,58/720,360/1280,106/720,.9]))
        self.assertEqual(len(pick(np.stack([result,result]))),2)
        for bad in (float('nan'),float('inf'),1.1,-.001):
            tensor[0,4,1]=bad
            with self.assertRaises(ValueError):
                proposals(tensor,(720,1280),1280)

    def test_prior_shift_maps_the_same_patch_not_an_adjacent_pixel(self):
        im = np.random.default_rng(2).integers(20,180,(300,400,3),dtype=np.uint8)
        old = np.roll(im,(-2,3),axis=(0,1))
        x,y = points(np.array([[.3,.6,.4,.65],[.7,.2,.8,.3]]),400,300)
        self.assertTrue(np.allclose(patches(im,x,y),patches(old,x,y,-3,2),atol=1))

    def test_no_previous_view_means_no_temporal_vote(self):
        torch.set_num_threads(2)
        im = np.zeros((120,180,3),np.uint8)
        proposals = np.array([[[.25,.2,.35,.3,.4]]]*2,np.float32)
        current = dict(group='s',stamp=500,watch='abc'),im,np.zeros((60,90),np.uint8),proposals
        status,(boxes,pixels) = observe(current,[],None)
        self.assertEqual(status,0)
        self.assertEqual(pixels.shape,(2,SIDE,SIDE,9))
        data = [(boxes,pixels,status)]
        self.assertEqual(predict(PatchNet(True),data,'cpu',True),[None])
        self.assertIsNotNone(predict(PatchNet(False),data,'cpu',False)[0])

    def test_box_refinement_is_reversible_and_limited(self):
        gt = np.array([.44,.32,.5,.39])
        candidates = augment(gt,22)
        moved = adjust(candidates,targets(candidates,gt))
        self.assertTrue(all(matched(gt,p)>.999 for p in moved))
        self.assertTrue(np.array_equal(candidates,augment(gt,22)))
        clipped = adjust(candidates,np.full_like(candidates,100))
        self.assertTrue((clipped<=1).all() and (clipped>=0).all())

    def test_training_excludes_unknown_frames_and_overlapping_times_across_views(self):
        box = [.5,.5,.6,.6]
        geom = np.array([[.1,.1,.2,.2], *augment(box,123)])
        rows = [dict(event='same',stamp=stamp,t=t,box=b)
                for stamp,t,b in [(2000,0,box),(2060,60,box),(1300,-700,None),
                    (1940,-600,None),(2050,50,None),(1000,-1000,None)]]
        data = [(geom,None,i!=5) for i in range(len(rows))]
        before = pools(rows,data)[3]
        self.assertEqual([v[0] for v in before],[2])

    def test_zero_margin_missing_positions_and_alarms(self):
        box = [.3,.4,.37,.45]
        raw = dict(watch='photo',cue=None,good=True,weak=False,alarm=False,follow=False)
        guess = dict(watch='photo',temporal=dict(score=2.,before=box,box=box))
        def call(limit=1.,**overrides):
            return decisions({**raw,**overrides},guess,dict(temporal=limit))['temporal']['extra']
        self.assertEqual(call(),box)
        for kwargs in (dict(limit=2),dict(good=False),dict(cue=box),dict(alarm=True),dict(follow=True)):
            self.assertIsNone(call(**kwargs))
        with self.assertRaises(ValueError):
            call(watch='other')
        template = dict(watch='photo',single=None,temporal=None)
        unknown = decisions(raw,template,dict(temporal=1,single=1))
        rows = [dict(**unknown,stamp=0,group='A',event='E',box=box)]
        summary = compare(rows)
        self.assertEqual(summary['frames'],1)
        self.assertEqual(summary['temporal']['combined']['matched'],0)

    def test_score_calibration_cannot_take_a_threshold_from_missing_results(self):
        rows = [dict(event='a',stamp=10,t=-600,box=None)]*60
        with self.assertRaises(ValueError):
            assess([None]*len(rows),rows)

    def test_extra_hint_sequences_are_per_camera(self):
        extra = dict(extra=True)
        rows = [dict(single=extra,temporal=extra,baseline=None,weak=False,group=cam,stamp=stamp)
                for cam,stamp in [('a',0),('b',30),('a',300),('a',601)]]
        self.assertEqual(workload(rows)['temporal'],dict(extra=4,without_weak=4,runs=3))

    def test_weather_no_station_substitution_carry_forward_or_future(self):
        stamp = datetime(2026,12,17,16,tzinfo=timezone.utc)
        site = '04501'
        row = dict(camera='Schmuecke-SW',met_station=dict(station=site),smoke_label=None,
                   field_evidence=False,utc=stamp.isoformat(),dwd={'TU':{'RF_10':'97'},'VV':{'V_VV':'80'}})
        key = stamp.strftime('%Y%m%d%H%M')
        lookup = {site:{key:(7.2,'2')}}
        self.assertEqual(weather(row,lookup)['visibility_m'],80)
        self.assertIsNone(weather(row,{site:{key:(-999,'2')}}))
        for dt in (-10,10):
            later = dict(row,utc=(stamp+timedelta(minutes=dt)).isoformat())
            self.assertIsNone(weather(later,lookup))
        with self.assertRaises(ValueError):
            weather(dict(row,camera='Wasserkuppe-SW'),lookup)
        with self.assertRaises(ValueError):
            weather(dict(row,field_evidence=True),lookup)

"""Smoke training and replay invariants on local synthetic inputs only."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

try:
    import cv2
    import numpy as np
    import torch
except ImportError as err:
    raise unittest.SkipTest('Requires the offline detector training environment') from err

from scripts.fire_bench import save
from scripts.fire_codec_pairs import split, PARTS
from scripts.fire_codec_replay import live_views, merge, opportunities, coverage, geometry
from scripts import fire_codec_train as fit
from scripts.fire_codec_views import features


class CameraTests(unittest.TestCase):
    def test_training_and_validation_do_not_share_dates_views_or_pixels(self):
        for key in ('site','event','group','digest'):
            data = {p:[dict(site=p,event=p,group=p,digest=p)] for p in PARTS}
            split(data)
            data['timeline'][0][key] = 'valid'
            with self.assertRaises(ValueError):
                split(data)

    def test_no_negatives_from_future_missing_labels_or_later_camera_onset(self):
        def rec(at,t,box=None):
            return dict(stamp=at,event='one',box=box,t=t,target=True)
        rows = [rec(0,-300),rec(10,-490),rec(300,0,[.1,.1,.2,.2]),
                rec(301,1),rec(360,60,[.1,.1,.2,.2]),rec(381,81,[.2,.2,.3,.3])]
        states = [('ok',None)]*5+[('alignment',None)]
        self.assertEqual(fit.choose_targets(rows,states),[[2],[4],[0]])

    def test_online_replay_uses_only_two_earlier_frames_of_same_view(self):
        rows = [dict(stamp=t,group=g,size=[960,720],digest=f'{t}-{g}')
                for t,g in [(600,'a'),(0,'a'),(300,'a'),(900,'b'),(1200,'a')]]
        def read(folder,r,mode):
            return r['digest']
        def image(now,past):
            self.assertEqual((now,past),('600-a',['300-a','0-a']))
            return np.zeros((1,))
        with patch('scripts.fire_codec_replay.evidence',read), patch('scripts.fire_codec_replay.features',image):
            result = {i:state for i,state,_ in live_views(None,rows)}
        self.assertEqual(result,{0:'ok',1:'history',2:'history',3:'history',4:'history'})
        with self.assertRaises(ValueError),patch('scripts.fire_codec_replay.evidence',read):
            list(live_views(None,rows[1:2]*2))

    def test_later_camera_does_not_calibrate_away_smoke_already_visible_elsewhere(self):
        box = [.1,.2,.2,.4]
        def frame(stamp,relative,truth=None):
            return dict(event='one',stamp=stamp,t=relative,box=truth)
        rows = [frame(t,t-500) for t in range(50)]
        rows += [frame(500,0,box),frame(551,-120),frame(611,-60),frame(671,0,box)]
        guesses = [dict(state='ok',score=.08)]*50+[dict(state='ok',score=.85,box=box)]*4
        result = fit.calibrate(rows,guesses)
        self.assertEqual((result['negative'],result['limit'],result['early'],result['hits']),(50,.08,1,2))

    def test_equal_size_control_uses_identical_images_and_labels(self):
        rng = np.random.default_rng(6)
        data = [('ok',rng.integers(0,256,(2,16,16,12),dtype=np.uint8)) for _ in range(18)]
        targets = [dict(box=[.1,.1,.2,.4] if i<11 else None) for i in range(18)]
        pools = [range(4),range(4,11),range(11,18)]
        def draw(arm):
            return fit.batch(targets,data,pools,np.random.default_rng(80),arm)
        x,y = draw('paired')
        alt,labels = draw('mixed')
        still,first = draw('plain')
        self.assertTrue(torch.equal(x,alt) and torch.equal(y,labels))
        self.assertTrue(torch.equal(still,x[1::2]) and torch.equal(first,y[1::2]))
        self.assertTrue(torch.equal(y[::2],y[1::2]))

    def test_no_registration_on_textureless_view(self):
        pixels = np.zeros((320,480,3),np.uint8)
        gray = cv2.cvtColor(pixels,cv2.COLOR_BGR2GRAY)
        self.assertIsNone(features((pixels,gray),[(pixels,gray)]*2))

    def test_wrong_bytes_never_join_and_peak_never_replaces_alarms(self):
        base = dict(digest='key',watch='one',cue=None,alarm=False,weak=True,good=True,follow=False)
        pred = dict(state='ok',score=.6,box=[.1,.1,.2,.2])
        outputs = dict(digest='key',watch='one',state='ok',plain=pred,mixed=pred,paired=pred)
        limits = dict(plain=.6, mixed=.6, paired=.55)
        with self.assertRaises(ValueError):
            merge(base,dict(outputs,watch='two'),limits)
        row = merge(base,outputs,limits)
        self.assertIsNone(row['plain']['extra'])
        self.assertEqual(row['paired']['extra'],pred['box'])
        self.assertFalse(row['alarm'])
        self.assertEqual(opportunities([row])['paired']['newly_flagged'],0)
        for change in [dict(alarm=True),dict(follow=True),dict(good=False),dict(cue=[.5,.5,.6,.6])]:
            row = merge(dict(base,**change),outputs,limits)
            self.assertIsNone(row['paired']['extra'])
            self.assertEqual(row['paired']['combined'],change.get('cue'))

    def test_missing_views_and_subthreshold_locations_count_separately(self):
        empty = dict(state='history',cue=None,box=[.2,.2,.3,.3],group='a',event='day1')
        blank = dict(peak=None,extra=None,combined=None)
        miss = dict(empty,plain=blank,mixed=blank,paired=blank)
        other = dict(miss,state='ok',group='b',paired=dict(blank,peak=miss['box']))
        result = coverage([miss,other])
        self.assertEqual(result['total'],dict(frames=2,groups=2,dates=1))
        self.assertEqual(result['usable']['groups'],1)
        self.assertEqual(result['paired']['peak']['frames'],1)
        self.assertEqual(result['paired']['combined']['frames'],0)

    def test_error_diagnosis_never_corrects_the_original_prediction(self):
        ref = [.25,.25,.5,.5]
        far = [.5,.25,.75,.5]
        tiny = [.35,.35,.4,.4]
        examples = [dict(box=ref,mixed=dict(peak=list(box))) for box in (far,tiny)]
        stats = geometry(examples,'mixed')
        self.assertEqual(stats,dict(total=2,center_inside=1,correct_center_only=1,
                                    correct_size_only=1,median_pixels=60.))
        self.assertEqual([x['mixed']['peak'] for x in examples],[far,tiny])


class RestartTests(unittest.TestCase):
    def test_resume_after_interruption_uses_exact_same_weights(self):
        rng = np.random.default_rng(8)
        records = [dict(box=[.12,.2,.16,.24] if i<11 else None) for i in range(18)]
        views = [('ok',rng.integers(0,256,(2,64,96,12),dtype=np.uint8)) for _ in records]
        pools = [list(range(4)),list(range(4,11)),list(range(11,18))]
        negative = dict(t=-300,stamp=0,event='day',box=None)
        args = ['cpu','experiment','paired',records,views,[negative]*51,views[:17]*3,pools]
        def interrupt(file,log):
            if len(log)==2:
                raise InterruptedError
            save(file,log)
        original = torch.get_num_threads()
        self.addCleanup(torch.set_num_threads,original)
        torch.set_num_threads(2)
        with (TemporaryDirectory() as tmp, patch.object(fit,'STEPS',1), patch.object(fit,'EPOCHS',4),
              redirect_stdout(StringIO())):
            parent = Path(tmp)
            expected = fit.fit(parent/'full',*args)
            with patch.object(fit,'save',interrupt), self.assertRaises(InterruptedError):
                fit.fit(parent/'resume',*args)
            with self.assertRaises(ValueError):
                fit.fit(parent/'resume','cpu','wrong',*args[2:])
            actual = fit.fit(parent/'resume',*args)
            self.assertEqual(expected['limit'],actual['limit'])
            a,b = (torch.load(parent/key/'model-04.pt',map_location='cpu',weights_only=True)
                   for key in ('full','resume'))
            self.assertTrue(all(torch.equal(a[k],b[k]) for k in a))

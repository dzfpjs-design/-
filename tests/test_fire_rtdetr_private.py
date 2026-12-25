"""Synthetic query contract, timing accounting and opt-in native inference."""
import json
import os
from pathlib import Path
import tempfile
import unittest

from scripts import fire_rtdetr_private as rt, fire_rtdetr_score as score

AREA = [.25,.25,.5,.5]
OTHER = [0.,0.,.2,.3]


def detector(probability,box=AREA):
    return dict(score=probability,box=box)


def sample(t,location=AREA,group='one',kind='annotated'):
    return dict(part='p',t=t,stamp=t+1000,group=group,kind=kind,
                truth=[AREA] if kind=='annotated' else [],choices={'main':location})


class Evidence(unittest.TestCase):
    def test_agreement_preserves_existing_boxes_and_cannot_promote_alone(self):
        for x in (None,OTHER):
            base = dict(plain=x,dual=x,swap=x)
            self.assertEqual(score.decisions(detector(.8),x,base)['corroborated'],x)
        added = dict(plain=AREA,swap=AREA,dual=None)
        self.assertIsNone(score.decisions(detector(.9,OTHER),None,added)['corroborated'])
        self.assertEqual(score.decisions(detector(.001),None,added)['corroborated'],AREA)
        with self.assertRaises(ValueError):
            score.decisions(detector(.3),OTHER,added)

    def test_cutoffs_missing_and_misplaced_location(self):
        self.assertIsNone(score.decisions(detector(.02),None)['rt_default'])
        self.assertEqual(score.decisions(detector(.02),None)['rt_comparison'],AREA)
        self.assertEqual(score.decisions(detector(.1),None)['rt_default'],AREA)
        for bad in (detector(float('nan')),detector(.1,None),detector(.1,[0,0,0,0])):
            with self.assertRaises(ValueError):
                score.decisions(bad,None)
        result = score.measures([sample(0,OTHER),sample(60),sample(80,group='two'),
            sample(3,group='three',kind='missing_annotation')],'main',full_clock=True)
        self.assertEqual(result['early_response_groups'],1)
        self.assertEqual(result['early_located'],1)
        self.assertEqual(result['early_before_60'],0)
        self.assertEqual(result['first_prompt_correct'],0)
        self.assertEqual(result['unmarked_first_minute'],1)

    def test_no_credit_for_backdating_or_borrowing_from_another_stream(self):
        rows = [sample(60),sample(0,group='two'),sample(-1,kind='pre_onset')]
        result = score.measures(rows,'main',full_clock=True)
        self.assertEqual(result['first_prompt_correct'],1)
        self.assertEqual(result['first_prompt_under_60'],1)
        self.assertEqual(result['early_located'],2)
        self.assertEqual(result['pre_frames'],1)
        with self.assertRaises(ValueError):
            score.groups([sample(1),sample(1)])
        daily = [sample(t,kind='watchday') for t in (601,0,300)]
        count = score.measures(daily,'main',full_clock=True)
        self.assertEqual((count['day_runs'],count['day_frames'],count['located_frames']),(2,3,0))

    def test_corruption_and_redirection(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp).resolve()/'image'
            p.write_bytes(b'changed')
            with self.assertRaises(ValueError):
                rt.verified(p,'0'*64)
            pin = rt.sha256(p.read_bytes()).hexdigest()
            other = p.with_name('link')
            other.symlink_to(p)
            with self.assertRaises(ValueError):
                rt.verified(other,pin)
            self.assertEqual(rt.verified(p,pin),b'changed')

    def test_resume_requires_consistent_image_and_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp).resolve()
            (p/'rows').mkdir()
            blob = b'example'
            (p/'sample').write_bytes(blob)
            pin = rt.sha256(blob).hexdigest()
            info = dict(key=pin,image=pin,plan='one',stream='original')
            checkpoint = p/'rows'/(pin+'.json')
            checksum = rt.freeze(checkpoint,dict(info=info,checksum=rt.digest(info)))
            row = pin,pin,'sample','original'
            self.assertEqual(rt.one((p,p,'one',row)),(pin,checksum))
            with self.assertRaises(ValueError):
                rt.one((p,p,'two',row))
            checkpoint.write_bytes(checkpoint.read_bytes().replace(b'original',b'gateway'))
            with self.assertRaises(ValueError):
                rt.one((p,p,'one',row))

    def test_separate_classes_clipping_activation_and_invalid_shapes(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest('Requires NumPy')
        b = np.broadcast_to(np.array([.1,.5,.3,.2],np.float32),(1,300,4)).copy()
        b[0,2,:2] = [.8,.8]
        s = np.zeros((1,300,2),np.float32)
        s[0,1,0],s[0,2,1] = 1,4
        rows = np.concatenate([b*768,1/(1+np.exp(-s))],axis=2).transpose(0,2,1).copy()
        data = dict(logits=s,boxes=b,detections=rows)
        pred = rt.convert(data)
        self.assertEqual(pred['smoke']['box'][0],0)
        self.assertGreater(pred['flame']['box'][0],.6)
        self.assertGreater(pred['flame']['score'],pred['smoke']['score'])
        for wrong in [rows.transpose(0,2,1),rows/2,np.full_like(rows,np.nan)]:
            with self.assertRaises(ValueError):
                rt.convert(dict(data,detections=wrong))

    @unittest.skipUnless(os.getenv('GA_RT_CHECK'),'Pinned local runtime and public source required')
    def test_real_cpu_replay_after_restart(self):
        root = Path(os.environ['GA_RT_CHECK']).resolve()
        out = Path(os.environ['GA_RT_REPORT']).resolve()
        index = json.loads(rt.verified(out/'early.json',score.EARLY))
        rt.init(Path(os.environ['RT_PACKAGE']).resolve())
        frame = next(row for row in rt.inputs(root) if row[3]=='original')
        _,key,path,_ = frame
        expected = json.loads(rt.verified(out/'rows'/(key+'.json'),index['images'][key]))['info']
        self.assertEqual(rt.predict(rt.verified(root/path,key)),expected['heads'])

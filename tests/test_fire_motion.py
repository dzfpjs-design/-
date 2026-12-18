"""No operational alarm, archived consent or live camera is needed for these checks."""
from importlib.util import find_spec
import os
from pathlib import Path
from unittest import TestCase,skipUnless

READY=all(find_spec(k) for k in ('numpy','torch','cv2','PIL'))
if READY:
    import numpy as np
    import torch
    from scripts import fire_motion_frames as inputs,fire_motion_net as net
    from scripts import fire_motion_train as fit,fire_motion_replay as replay,fire_motion_report as report

REGION=[.21,.31,.26,.36]
OTHER=[.5,.5,.56,.56]


def input_rows(n=9):
    return [dict(group='20261104_cam',digest=str(i),size=[900,600],stamp=i*60) for i in range(n)]


def record(t,found=None):
    return dict(stamp=t,group='one',key=str(t),reported=found,base=None,state='ok',
                kind='annotated' if t>=0 else 'pre_onset',truth=[REGION] if t>=0 else [],
                seconds=t,signals=dict(joint=found),scores={})


@skipUnless(READY,'Needs CPU vision and PyTorch')
class MotionTests(TestCase):
    def test_history_is_past_only_and_breaks_on_camera_clocks_and_lost_frames(self):
        rows=input_rows()
        self.assertEqual(inputs.sequence(rows,5),list(range(6)))
        self.assertFalse(inputs.sequence(rows,4))
        rows[6]['stamp']=-40
        self.assertEqual(inputs.sequence(rows,5),list(range(6)))
        for defect in (dict(size=[800,400]),dict(stamp=231),dict(group='other'),
                       dict(digest='3'),dict(stamp=-60)):
            r=input_rows()
            r[2].update(defect)
            self.assertFalse(inputs.sequence(r,6))
        rows=input_rows()
        proof=[dict(key=r['digest'],refs=[str(j) for j in inputs.sequence(rows,i)[:-1]],
                    state='history' if i<5 else 'ok') for i,r in enumerate(rows)]
        inputs.check(rows,proof)
        proof[6]['refs'][1]='8'
        with self.assertRaises(ValueError):
            inputs.check(rows,proof)

    def test_temporal_controls_keep_scene_and_do_not_modify_input(self):
        a=np.arange(12,dtype='uint8')[None,None,:]
        x,y,z=replay.variants([a])
        self.assertEqual(x[0,0,0].tolist(),list(range(12)))
        self.assertEqual(y[0,0,0].tolist(),[8,9,6,7,4,5,2,3,0,1,10,11])
        self.assertEqual(z[0,0,0].tolist(),[128]*10+[10,11])
        self.assertEqual(a[0,0].tolist(),list(range(12)))

    def test_training_denies_evaluation_and_repeated_day(self):
        for part in replay.PARTS:
            with self.assertRaises(ValueError):
                fit.data(None,part)
        one=input_rows()
        for data in ([dict(one[0],group='20261104_new',digest='unused')],
                     [dict(one[0],group='20261116_cam',digest='other')],
                     [dict(one[0],group='20261125_new')]):
            with self.assertRaises(ValueError):
                replay.disjoint(fit.identities(one),fit.identities(data))

    def test_calibration_rejects_bad_controls_and_never_grants_perfect_ties(self):
        rows=[(None,None,-700)]*3+[(None,None,None)]*3+[(None,REGION,0),(None,OTHER,60)]
        cases=[dict(score=s,box=REGION) for s in (2,2,5,3,7,3,3.1,4)]
        out=fit.calibrate(rows,cases)
        self.assertEqual((out['cutoff'],out['prior_hints'],out['ridge_hints']),(3,1,1))
        self.assertEqual((out['early'],out['labels']),(1,2))
        rows[0]=(None,None,60)
        with self.assertRaises(ValueError):
            fit.calibrate(rows,cases)
        with self.assertRaises(ValueError):
            fit.calibrate(rows[3:],cases[3:])

    def test_joint_policy_preserves_primary_even_if_wrong_and_abstains_without_history(self):
        f=input_rows()[0]
        ref=dict(key='0',base=OTHER)
        item=dict(key='0',state='ok',scores={'ordered':dict(box=REGION,score=2)})
        a=report.align(f,item,ref,1)
        self.assertEqual(a['signals']['joint'],OTHER)
        ref['base']=None
        self.assertEqual(report.align(f,item,ref,1)['signals']['joint'],REGION)
        self.assertIsNone(report.align(f,item,ref,2)['signals']['joint'])
        empty=dict(key='0',state='unstable',scores={})
        self.assertIsNone(report.align(f,empty,ref,1)['signals']['joint'])
        with self.assertRaises(ValueError):
            replay.check([empty],[item])
        with self.assertRaises(ValueError):
            replay.check([item],[item])
        with self.assertRaises(ValueError):
            report.align(f,item,dict(ref,stamp=82),1)

    def test_late_and_wrong_box_counts_include_unavailable_frames(self):
        rows=[record(-66,REGION),record(0,OTHER),record(60,REGION),
              dict(record(0),key='missing',group='missing',state='history')]
        total=report.archived(rows,'joint',{'one'})
        self.assertEqual((total['early_views'],total['early_hits'],total['recovered']),(2,1,1))
        self.assertEqual(total['early_no_prior'],0)
        self.assertEqual(total['strict'],0)
        self.assertEqual(total['missing'],{'ok':2,'history':1})

    def test_camera_change_and_frozen_input_do_not_invent_a_valid_clip(self):
        a=np.zeros((inputs.H,inputs.W),dtype=np.uint8)
        self.assertIsNone(inputs.encode([(np.zeros((*a.shape,3),np.uint8),a)]*6))
        with self.assertRaises(ValueError):
            inputs.encode([])

    def test_model_uses_order_and_has_trainable_gradients(self):
        torch.manual_seed(470)
        net.clips.init()
        torch.set_num_threads(1)
        model=net.Motion().eval()
        a=np.random.default_rng(13).integers(30,220,(64,64,12),dtype=np.uint8)
        x,y,z=replay.variants([a])
        pred=model(net.tensor(np.concatenate([x,y,z]),'cpu'))
        self.assertEqual(tuple(pred.shape),(3,5,16,16))
        self.assertFalse(torch.allclose(pred[0],pred[1]))
        loss=net.loss(pred,torch.tensor([[8.,13.,42.,53.],[0.,0.,0.,0.],[2.,1.,8.,9.]]))
        loss.backward()
        self.assertTrue(all(p.grad is not None and torch.isfinite(p.grad).all() for p in model.parameters()))
        with self.assertRaises(ValueError):
            model(torch.zeros((1,12,33,32)))

    @skipUnless(os.getenv('GA_FIRE_RESEARCH'),'Needs original training and replay files')
    def test_actual_frozen_model_restores(self):
        root=Path(os.environ['GA_FIRE_RESEARCH']).resolve()
        plan=fit.read(root/inputs.HOME/'fit/selected.json',replay.SELECTED)
        model,cutoff=fit.load(root,'cpu')
        self.assertEqual(cutoff,plan['calibration']['cutoff'])
        self.assertFalse(model.training)

    def test_center_lock_rejects_edge_jump_or_nonfinite_extent(self):
        from scripts import fire_motion_edges as edges
        box=np.asarray(REGION)
        self.assertEqual(edges.project(box,[np.array(OTHER)*edges.NORM]),REGION)
        with self.assertRaises(ValueError):
            edges.project(box,[[float('nan'),8,20,40]])
        expanded=np.array([.2,.3,.28,.38])
        np.testing.assert_allclose(edges.project(box,[expanded*edges.NORM]),expanded)

    def test_correction_cannot_discard_base_or_invent_new_timing(self):
        from scripts import fire_motion_verify as audit
        row=record(60,OTHER)
        row['signals'].update(ordered=OTHER,refined=REGION)
        result=audit.compare([row],set())
        self.assertEqual(result['early'],dict(kept=0,lost=0,gained=1))
        row['base']=OTHER
        with self.assertRaises(ValueError):
            audit.compare([row],set())
        row['base']=None
        row['signals']['joint']=None
        with self.assertRaises(ValueError):
            audit.compare([row],set())

    @skipUnless(os.getenv('GA_FIRE_RESEARCH'),'Needs closed camera archive')
    def test_frozen_choices_and_operator_workload(self):
        from scripts import fire_motion_verify as audit
        root=Path(os.environ['GA_FIRE_RESEARCH']).resolve()
        home=root/inputs.HOME
        baseline=fit.read(home/'summary.json',audit.BASE)
        self.assertEqual(report.audit(root,audit.PREDICTIONS),baseline)
        tagged=fit.read(home/'refined.json','b218f5fa098445ed2a5da6955733c2e2e9f3b41cdaf31fdd419a251ab56c53de')
        self.assertEqual(tagged['strict'],audit.calibration(root))
        self.assertEqual(tagged['strict']['cutoff'],baseline['cutoff'])
        self.assertEqual(tagged['result']['full'],dict(gained=2,kept=20,lost=0))
        self.assertEqual(baseline['images'],12685)
        self.assertEqual(baseline['days']['reserved']['length'],1440)
        self.assertEqual(baseline['days']['reserved']['methods']['joint']['episodes'],7)
        self.assertFalse(audit.restore(root,'cpu').training)

    def test_resume_checks_commits_and_preserves_interrupted_calibration(self):
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from scripts import fire_motion_resume as resume
        with TemporaryDirectory() as tmp,patch.object(fit,'EPOCHS',2),patch.object(fit,'CHECKS',(1,2)):
            d=Path(tmp)
            scores=[dict(box=REGION,score=j) for j in range(6)]
            truth=[(None,None,-600)]*2+[(None,None,None)]*2+[(None,REGION,0)]*2
            first=inputs.maps.store(d/'1.pt',b'old')
            records=inputs.maps.seal(d/'1-calibration.json',scores)
            row=dict(epoch=1,plan='p',checkpoint=first,scores=records,calibration=fit.calibrate(truth,scores))
            inputs.maps.seal(d/'1.json',row)
            (d/'2.pt').write_bytes(b'partial')
            (d/'2-calibration.json').write_bytes(b'partial')
            self.assertEqual(resume.verify(d,'p',truth),1)
            resume.preserve(d,1)
            self.assertEqual((d/'1.pt').read_bytes(),b'old')
            self.assertEqual(len(list((d/'incomplete').iterdir())),2)
            with self.assertRaises(ValueError):
                resume.preserve(d,0)
            row['calibration']['cutoff']=-20
            (d/'1.json').write_bytes(fit.serialize(row))
            with self.assertRaisesRegex(ValueError,'threshold'):
                resume.verify(d,'p',truth)

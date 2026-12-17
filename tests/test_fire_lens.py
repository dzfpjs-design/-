"""Offline fire proposal tests independent of proprietary weights or PostgreSQL."""
import os
from importlib.util import find_spec
from pathlib import Path
from unittest import TestCase, skipUnless

ML = all(find_spec(x) is not None for x in ("torch", "cv2", "numpy", "PIL"))

if ML:
    import torch
    import numpy as np
    from scripts import fire_lens_detect as lens, fire_lens_cases as cases, fire_lens_verify as check
    from scripts import fire_lens_score as score, fire_lens_features as inputs, fire_lens_rank as rank
    from scripts import fire_lens_series as series, fire_lens_calibrate as calibrated
    from scripts import fire_lens_results as results, fire_lens_review as viewer


@skipUnless(ML, "Offline vision environment required")
class Lens(TestCase):
    def test_pairing_does_not_reuse_controls_or_mix_sites(self):
        rows=[dict(seconds=t,stamp=5000+t,truth=[1] if t>=0 else [],
                   kind='pre_onset' if t<0 else 'other',site='s',group='p')
              for t in (-900,-600,-540,-1,0,60,61)]
        self.assertEqual([(p['seconds'],n['seconds']) for p,n in cases.paired(rows)],[(0,-600),(60,-540)])
        with self.assertRaises(ValueError):
            list(cases.paired(rows[:2]+rows[3:]))
        rows[1]['site']='x'
        with self.assertRaises(ValueError):
            list(cases.paired(rows))

    def test_exclude_reference_frame_leakage_and_reused_calendar_date(self):
        groups=[]
        for i,day in enumerate(('20240101','20250302')):
            entries,labels=[],[]
            for tick in (-600,0):
                key=day+str(tick)
                entries.append((dict(key=key,refs=[key+'ref']),None))
                labels.append(dict(pair=day+'0',key=key,group=day+'cam',part='a',site='x',
                                   seconds=tick,boxes=[] if tick<0 else [[.1,.1,.3,.3]]))
            groups.append((entries,labels))
        score.check_split(groups)
        entries[0][0]['refs']=['202401010']
        with self.assertRaisesRegex(ValueError,'overlap'):
            score.check_split(groups)
        entries[0][0]['refs']=[]
        for row in labels:
            row['group']='20240101other'
        with self.assertRaisesRegex(ValueError,'overlap'):
            score.check_split(groups)

    def test_padding_reversal_and_invalid_rows(self):
        image=np.zeros((48,128,3),np.uint8)
        for square in (True,False):
            tensor,params=lens.pack(image,256,square)
            self.assertEqual(tensor.shape,(1,3,256 if square else 96,256))
            l,t,w,h=params
            values=np.array([[[l+w/2],[t+h/2],[w/2],[h/2],[.00015]]],np.float32)
            np.testing.assert_allclose(lens.decode(values,params)[0],[.25,.25,.75,.75,.00015])
            for invalid in (np.nan, np.inf, -.01, 1.1):
                values[0,4]=invalid
                with self.assertRaises(ValueError):
                    lens.decode(values,params)

    def test_local_change_keeps_neutral_frame_and_clips_without_wraparound(self):
        a=np.full((40,80,3),234,np.uint8)
        delta=np.full((20,40),128,np.uint8)
        np.testing.assert_array_equal(lens.enhance(a,delta),a)
        delta[:,:10]=255
        delta[:,30:]=0
        b=lens.enhance(a,delta)
        self.assertEqual([int(b[20,i,0]) for i in (0,40,79)],[255,234,192])

    def test_weak_proposal_is_not_a_top_one_hit(self):
        truth=[[.1,.1,.3,.3]]
        pred=np.array([[.6,.6,.8,.8,.91],[.1,.1,.3,.3,.006]])
        self.assertEqual(score.level(pred,truth),(.006,.91,0))
        self.assertEqual(score.level(pred,[]),(0,.91,0))

    def test_crop_and_coordinate_regression(self):
        img=np.full((50,50,8),128,np.uint8)
        img[18:32,18:32,0]=200
        proposal=np.array([[.4,.4,.6,.6,.125]],np.float32)
        patches=inputs.tiles(img,proposal)
        self.assertEqual(patches.shape,(1,8,16,16))
        self.assertEqual(int(patches[0,0,8,8]),200)
        truth=[[.37,.385,.615,.576]]
        delta=rank.targets(proposal,truth)
        np.testing.assert_allclose(rank.correct(proposal,delta),truth,atol=1.e-6)
        self.assertTrue(np.all(rank.targets(proposal,[])==0))
        with self.assertRaises(ValueError):
            rank.correct(proposal,np.full_like(delta,np.nan))

    def test_updates_are_finite_for_positive_and_control(self):
        model=rank.Verifier()
        x=torch.full((3,8,16,16),128,dtype=torch.uint8)
        pred=model(x,torch.zeros(3,13))
        y=torch.zeros_like(pred)
        y[0,0]=.8
        loss=rank.objective(pred,y)
        loss.backward()
        self.assertTrue(all(torch.isfinite(p.grad).all() for p in model.parameters()))

    def test_date_and_score_calibration_only_use_designated_controls(self):
        names=['20211201','20221102','20230618','20240807','20261119']
        partition={rank.fold(date) for date in names}
        if 0 not in partition:
            names.extend('202606%02d'%i for i in range(1,29))
        train,held=calibrated.dates([dict(group=d+cam) for d in names for cam in ('north','west')])
        self.assertEqual(len(train|held),len(set(names)))
        self.assertFalse(train&held)
        cutoff=calibrated.threshold([dict(key='x',score=.411),dict(key='y',score=.99)],
                                     {'x':dict(boxes=[]),'y':dict(boxes=[[1]])})
        self.assertAlmostEqual(cutoff,.4111)
        with self.assertRaises(ValueError):
            calibrated.threshold([],{})

    def test_local_signal_and_spatial_agreement(self):
        box=[.3,.3,.5,.5]
        img=np.full((100,100),128,np.uint8)
        self.assertEqual(series.contrast(img,box),0)
        img[30:50,30:50]=158
        self.assertEqual(series.contrast(img,box),6)
        a=[*box,.3]
        self.assertEqual(series.policy(dict(coarse=a,fine=a,change=6)),
                         dict(paired=box,strict=None,contrast=box))
        self.assertIsNone(series.choose(a,[.7,.7,.99,.99,.6],.1))
        self.assertIsNone(series.choose(a,None,.1))

    def test_temporal_ranker_can_only_veto(self):
        box=[.3,.3,.5,.5]
        check_region=dict(after=[.31,.32,.51,.52],score=.7)
        self.assertEqual(check.gate(box,check_region,.6,.25),box)
        self.assertIsNone(check.gate(None,check_region,.6,.25))
        self.assertIsNone(check.gate(box,None,.6,.25))
        self.assertIsNone(check.gate(box,check_region,.71,.25))
        self.assertIsNone(check.gate(box,dict(after=[.6,.6,.77,.88],score=.84),.6,.25))
        with self.assertRaises(ValueError):
            check.gate(box,dict(after=box,score=np.nan),.6,.25)

    def test_verify_keeps_original_and_requires_one_vote_per_proposal(self):
        from copy import deepcopy
        box=[.15,.25,.45,.47]
        lens_row=dict(coarse=[*box,.4],fine=[*box,.3],change=1.2)
        mark=[.3,.6,.5,.8]
        vote={'a':dict(after=box,score=.8)}
        item=dict(key='a',base=mark,lens=lens_row,paired=mark,strict=mark,contrast=mark)
        with self.assertRaisesRegex(ValueError,'Missing'):
            results.combined([item],.7,{})
        results.combined([item],.7,vote)
        self.assertEqual(item['verified'],mark)
        self.assertEqual(item['overlap'],mark)
        with self.assertRaisesRegex(ValueError,'Repeated'):
            results.combined([item,deepcopy(item)],.7,vote)
        with self.assertRaisesRegex(ValueError,'Unmatched'):
            results.combined([],.7,vote)

    def test_gate_must_reject_unrelated_distractor_and_must_not_replace_primary(self):
        item=dict(key='f',base=None,lens=dict(coarse=[.1,.2,.3,.5,.5],fine=[.1,.2,.3,.5,.7],change=3.2))
        results.combined([item],.2,{'f':dict(after=[.45,.5,.6,.7],score=3.2)})
        self.assertIsNone(item['verified'])
        self.assertIsNone(item['overlap'])

    @skipUnless(os.environ.get('GA_FIRE_LENS'),"Private image archive required")
    def test_archive_snapshot(self):
        folder=Path(os.environ['GA_FIRE_LENS'])
        results=score.audit(folder)
        data=results['replay']['dual']
        self.assertEqual((data['frames'],data['controls'],data['at_50']),(49,49,1))
        self.assertEqual(results['rank']['replay']['accepted']['signals'],0)

    @skipUnless(os.environ.get('GA_FIRE_LENS'),"Private image archive required")
    def test_private_review_and_six_sequences(self):
        folder=Path(os.environ['GA_FIRE_LENS'])
        proof=viewer.views(folder.parent,folder)
        self.assertEqual(len(proof['groups']),28)
        self.assertEqual(sum(len(g['frames']) for g in proof['groups']),49)
        self.assertEqual(proof['metrics']['base'],['1 / 28','20 / 50','25 / 1332','0'])
        self.assertEqual(proof['metrics']['verified'],['5 / 28','29 / 50','36 / 1332','24'])
        self.assertEqual(proof['metrics']['paired'],['6 / 28','30 / 50','45 / 1332','69'])

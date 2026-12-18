"""Research outputs are paired with source clocks. No field observations or operational calls."""
from importlib.util import find_spec
import os
from pathlib import Path
from unittest import TestCase,skipUnless

READY=all(find_spec(k) for k in ('numpy','cv2','PIL','torch'))
if READY:
    from scripts import fire_auxiliary_score as audit,fire_alertcalifornia as cal,fire_weak_agreement as paired
    from scripts.fire_onset import fingerprint,serialize,read

BOX=[.12,.21,.18,.28]


def row(t,**kwargs):
    data=dict(t=t,stamp=t,truth=[BOX],group='one',cue=None,base=None,alarm=False,aux=.1,kind='annotated')
    return dict(data,**kwargs)


@skipUnless(READY,'Needs archived research runtime')
class CandidateTest(TestCase):
    def test_distinguishes_no_location_and_no_signal(self):
        samples=[row(-20,truth=[],kind='pre_onset',cue=BOX),row(0,truth=[],kind='missing_annotation',cue=BOX),
                 row(20,cue=BOX),row(60,base=BOX,alarm=True),row(60,group='two',cue=BOX)]
        result=audit.timing(samples)
        self.assertEqual(result['leads']['alarm'],dict(earlier={'one':40},added={'two':60}))
        self.assertEqual(result['results']['combined']['missing'],1)
        self.assertEqual(result['results']['combined']['strict'],0)
        self.assertEqual(result['results']['base']['first'],{'one':60})

    def test_missing_recovery_cannot_be_assumed_quiet(self):
        with self.assertRaises(ValueError):
            audit.proposal(row(1,aux=None))
        with self.assertRaises(ValueError):
            audit.proposal(row(1,aux=.55,restored=.550000001,aux_box=BOX))
        self.assertEqual(audit.proposal(row(1,aux=None,restored=.54,aux_box=BOX)),BOX)
        self.assertIsNone(audit.proposal(row(1,base=BOX,alarm=True,aux=.9,restored=.9,aux_box=BOX)))

    def test_stationary_groups_limit_drift_and_do_not_cross_cameras(self):
        a,b,c=[[x,.15,x+.12,.20] for x in (.1,.13,.16)]
        rows=[row(i*15,aux=.7,cue=box) for i,box in enumerate([a,b,c])]
        rows.extend([row(330,aux=.7,cue=c),row(631,aux=.7,cue=c),row(650,aux=.7,cue=c,group='new')])
        self.assertEqual(audit.controls(rows)['runs'],4)
        self.assertEqual(audit.controls(rows)['longest'],2)

    def test_two_model_agreement_is_only_an_offline_weak_cue(self):
        self.assertEqual(paired.agreement(.2,.2,BOX,BOX),BOX)
        for primary,aux in ((.1,.3),(.2,.5),(.5,.2),(.21,.19)):
            self.assertIsNone(paired.agreement(primary,aux,BOX,BOX))
        self.assertIsNone(paired.agreement(.4,.25,BOX,[.2,.3,.7,.4]))
        self.assertIsNone(paired.agreement(.4,.25,BOX,[0.,0.,1.,1.]))

    def test_camera_clock_and_no_history_after_view_change(self):
        self.assertEqual(cal.keyframe(dict(clock='01:00:59.99',stamp=3659.99)),365999)
        with self.assertRaises(ValueError):
            cal.keyframe(dict(clock='01:00:59.99',stamp=3660.))
        seq=[dict(group='first',size=[640,360],tick=i*1500) for i in range(11)]
        self.assertEqual(cal.history(seq,10),[0,2,4,6,8,10])
        seq[3]['group']='other'
        self.assertFalse(cal.history(seq,10))

    def test_boundary_does_not_replace_earlier_uncertain_time(self):
        rows=[dict(frame=i,tick=t,digest=str(i),size=[640,360]) for i,t in enumerate((0,4000,9999,10001))]
        base=[dict(key=r['digest'],alarm=False,base=None,extra=None) for r in rows]
        review=[dict(key=r['digest'],state='history',decisions={}) for r in rows]
        bounds=dict(first_candidate=1,last_no_distinct_plume=0,last_candidate_plus_60s=2,
                    next_after_60s=3,areas=[dict(frames=[1],xyxy=[320,180,410,200])])
        result=cal.compare(rows,bounds,base,review)
        self.assertEqual(result['first_frames'],2)
        self.assertEqual([r['edge'] for r in result['rows']],[False,False,True,True])
        with self.assertRaises(ValueError):
            cal.compare(rows,bounds,base[::-1],review)

    @skipUnless(os.getenv('GA_FIRE_RESEARCH'),'Needs private, pinned archive')
    def test_recompute_with_exact_original_outputs(self):
        root=Path(os.environ['GA_FIRE_RESEARCH']).resolve()
        score=audit.analyze(root)
        self.assertEqual(fingerprint(serialize(score)),paired.BASELINE)
        test=paired.evaluate(root,'e7e096fc455cb9e17a0c00b2b7ea097aa2fdf99ab129c01503d572b00602c157')
        self.assertEqual(fingerprint(serialize(test)),'65d838a6f2272237cde9db8c7052eca30afa2b664ab85fc695272619f2b0e72d')
        self.assertEqual(len(test['exact_recovery']),14)
        pin='3acb6e65d50dd4ed86297eeea7aa0ac89e6c6032f9415e5f20ca4d7e9ab36dde'
        self.assertEqual(cal.run(root,'compare',pin),'24c8b8240d12945d9b1c055cd9aace63f026931d01b1d5c2b2c2ebaef0326343')

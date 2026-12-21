"""Identity, time and burden checks for previously opened historical imagery."""
from datetime import datetime, timezone
from hashlib import sha256
import importlib.util
from unittest import TestCase, skipUnless

if importlib.util.find_spec('cv2') is not None:
    import numpy as np
    from scripts import fire_prior_smoke as trial
else:
    trial = None


def view(t, incident='incident', camera='east'):
    return dict(R=t, L=t-60, id=incident, camera=camera, start=t-120)


def capture(t, source='north'):
    image = np.random.default_rng(2).integers(0,256,(360,640,3),dtype=np.uint8)
    image[130:140,140:150] = t % 250
    frame = trial.SmokeFrame('offline',source,source,sha256(image.tobytes()).hexdigest(),
                             datetime.fromtimestamp(t, timezone.utc),0.)
    return trial.fixed.camera_view(frame,image)


@skipUnless(trial is not None, 'Needs the vision runtime')
class PriorSmoke(TestCase):
    def test_no_self_overlap_or_different_camera(self):
        data = dict(old=view(100), same=view(400), side=view(500,'other','west'),
                    future=view(800,'other'), overlap=view(720,'other'))
        self.assertEqual(trial.pairs(dict(old=data['old'],same=data['same'],side=data['side'])),[])
        data['overlap']['id']='third'
        rows = trial.pairs(data)
        self.assertFalse(any(p['previous']=='overlap' for p in rows))
        self.assertEqual({p['previous'] for p in rows if p['latest']},{'same'})
        self.assertEqual(trial.pairs(dict(reversed(list(data.items())))),rows)

    def test_earlier_at_start_is_excluded(self):
        self.assertEqual(trial.pairs(dict(old=view(100),new=view(220,'new'))),[])

    def test_unknown_membership_and_conflicting_geometry_are_excluded(self):
        record = dict(split='train',name='a',role='onset',camera='north',
                      frames=[dict(epoch=t) for t in [100,160]],
                      human=dict(L=100,R=160,group_last=160))
        controls = dict(split='val',name='b',role='no_smoke')
        overlap = dict(quarantined=[], remaining=['b'])
        joins = dict(a=dict(id='first',camera='north',issues=['uncertain_direction_or_range']))
        result = trial.select(dict(a=record,b=controls,c=dict(split='test')),overlap,joins)
        self.assertEqual(result,dict(views={},pairs=[],controls=['b']))
        joins['a']['issues']=[]
        overlap['quarantined']=[dict(same_camera_epochs=['a'])]
        self.assertEqual(trial.select(dict(a=record),overlap,joins)['views'],{})

    def test_prior_view_can_match_visually_but_must_not_change_support(self):
        check = trial.probe(capture(100400),dict(L=capture(100),R=capture(160)),[capture(100340)])
        self.assertEqual(check['local'],1)
        for key in ('L','R'):
            self.assertEqual(check[key],dict(visual=True,carried=False,support_changed=False))

    def test_gate_not_constant_and_respects_boundary(self):
        row = trial.probe(capture(600),dict(L=capture(419),R=capture(420)),[])
        self.assertFalse(row['L']['carried'])
        self.assertTrue(row['R']['carried'])
        self.assertTrue(row['R']['support_changed'])
        self.assertFalse(trial.probe(capture(600),dict(R=capture(420,'west')),[])['R']['carried'])

    def test_ambiguous_pre_onset_not_success(self):
        manual = dict(L=100,R=220,group_first=100,group_last=280)
        report = trial.arm([100,160,220,280],[False,True,True,False],manual)
        self.assertEqual(report,dict(first=160,before_L=False,before_R=True,by_R60=True,clean_L60=False))
        self.assertFalse(trial.arm([100,160,220,280],[False]*4,manual)['before_R'])

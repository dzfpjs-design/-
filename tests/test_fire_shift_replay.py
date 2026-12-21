"""Local unit tests for development-only smoke alignment and the comparison denominator."""
from dataclasses import replace
from datetime import datetime, timezone
from hashlib import sha256
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, skipUnless

from generic_agents.smoke_sequence import SmokeFrame

if find_spec('cv2') and find_spec('onnxruntime'):
    import numpy as np
    from scripts import fire_early_evaluate as evaluate, fire_early_specialist as trial
    from scripts import fire_shift_match as alignment, fire_shift_packets as packets
    from scripts import fire_shift_locations as places, fire_shift_replay as replay, fire_early_view
else:
    alignment = None


def frame(t, left=.38, score=.36):
    box = (left,.46,left+.10,.52)
    return SmokeFrame('a','cam','fixed',sha256(str(t).encode()).hexdigest(),
                      datetime.fromtimestamp(t,timezone.utc),score,box,.44,box)


def view(t, **kwargs):
    return SimpleNamespace(observation=replace(frame(t), **kwargs),pixels_sha256=str(t).encode())


@skipUnless(alignment, 'Requires local vision runtime')
class Motion(TestCase):
    def setUp(self):
        self.image = np.random.default_rng(82).integers(0,255,(360,640,3),dtype=np.uint8)
        self.before = alignment.prepare(self.image)

    def test_ignore_cloud_drift_and_register_only_landmarks(self):
        image = np.roll(self.image, -8, axis=1)
        image[170:] = np.roll(self.image[170:], 1, axis=1)
        g = alignment.estimate(alignment.prepare(image), self.before)
        self.assertEqual((g.dx,g.dy,g.tiles), (1,0,12))

    def test_dynamic_sky_with_static_foreground(self):
        image = self.image.copy()
        image[:165] = np.roll(image[:165], 8, axis=1)
        self.assertEqual(alignment.estimate(alignment.prepare(image), self.before),
                         alignment.Shift(0,0,12))

    def test_reject_pan_duplicate_mismatch_and_local_patch(self):
        images = (self.image, self.image[:,100:], np.roll(self.image, 4, axis=1),
                  np.full_like(self.image,25))
        for image in images:
            self.assertIsNone(alignment.estimate(alignment.prepare(image), self.before))
        other = np.zeros_like(self.image)
        other[:,190:450] = self.image[:,190:450]
        self.assertIsNone(alignment.estimate(alignment.prepare(other), self.before))

    def test_projection_direction_and_bounds(self):
        v = alignment.Shift(2,0,8)
        old = (.2,.3,.6,.66)
        box = alignment.transport(old,v)
        self.assertAlmostEqual(box[0],.2+2/640)
        self.assertAlmostEqual(alignment.transport(box,v,-1)[0],old[0])
        self.assertIsNone(alignment.transport((.95,.2,.999,.4),v))

    def test_supplement_never_boosts_primary_or_mismatched_scope(self):
        prior,now = frame(40),frame(100,.41)
        v = alignment.Shift(1,0,9)
        self.assertTrue(alignment.supplemental(now,prior,v))
        self.assertEqual(prior.box, frame(40).box)
        for old in [replace(prior,scope_id='b'), replace(prior,source_id='d'),
                    replace(prior,view_id='ptz'), frame(101), frame(-81),
                    frame(40,.41), frame(40,.66), frame(40,.38,.19)]:
            self.assertFalse(alignment.supplemental(now,old,v))
        self.assertFalse(alignment.supplemental(replace(now,score=.6),prior,v))
        self.assertFalse(alignment.supplemental(now,prior,alignment.Shift(3,0,12)))

    def test_projection_must_not_create_a_moving_signal_from_static_weak_repeat(self):
        old, now = frame(40,.40),frame(100,.405)
        self.assertFalse(alignment.supplemental(now,old,alignment.Shift(-2,0,7)))
        self.assertFalse(alignment.supplemental(frame(100,.407),old,alignment.Shift(2,0,7)))

    def test_image_duplicate_veto_even_for_a_low_score(self):
        current, prior = view(140),view(80)
        low = view(110,score=.02)
        low.pixels_sha256 = current.pixels_sha256
        self.assertFalse(replay.eligible(current,[(prior,None),(low,None)]))
        other = view(110,frame_id=current.observation.frame_id,score=.02)
        self.assertFalse(replay.eligible(current,[(prior,None),(other,None)]))
        self.assertFalse(replay.eligible(current,[(prior,None),(view(110,view_id='other'),None)]))

    def test_no_bridging_a_break_or_duplicate_time(self):
        current = view(240)
        self.assertFalse(replay.eligible(current,[(view(119),None)]))
        self.assertFalse(replay.eligible(current,[(view(138),None),(view(138),None)]))
        pairs = [(view(t),None) for t in (59,60,120,180,239)]
        self.assertEqual(replay.eligible(current,pairs), [pairs[3],pairs[2],pairs[1]])


@skipUnless(alignment, 'Requires local vision runtime')
class Replay(TestCase):
    def test_reject_missing_or_different_detection(self):
        vote = dict(sha256='a',yolo11n=dict(score=.23,response=False),temporal=dict(secondary=.12))
        row = dict(i=0,sha='a',score=.23,secondary=.12,box=[.3,.4,.5,.6],second_box=None)
        packet = dict(key='v',plan='f',rows=[row])
        self.assertEqual(packets.verify(packet,'f','v',[vote]),[row])
        for wrong in [[],[dict(row,score=.24)],[dict(row,sha='b')],[dict(row,box=[0,0,0,0])]]:
            with self.assertRaises(ValueError):
                packets.verify(dict(packet,rows=wrong),'f','v',[vote])

    def test_archive_arm_retains_existing_geometry(self):
        b = [.3,.3,.54,.56]
        v = dict(yolo11n=dict(response=True,score=.6,box=b),
                 temporal=dict(secondary=.4,response=True,alarm=True,box=b),smokeynet=None)
        decision = evaluate.decision(v,[[.75,[0,0,.2,.3]]],None)
        for k in ('terrain','assisted','full'):
            self.assertEqual(decision[k],(True,b))
        with self.assertRaises(ValueError):
            evaluate.decision(v,[],dict(box=b))

    def test_weak_floor_does_not_change_standalone_model(self):
        b = [.3,.3,.54,.56]
        v = dict(yolo11n=dict(response=False,score=.19,box=None),
                 temporal=dict(secondary=.49,response=False,alarm=False,box=None),smokeynet=None)
        decision = evaluate.decision(v,[[.50,b]],None)
        self.assertFalse(decision['assisted'][0])
        self.assertTrue(decision['full'][0])
        self.assertIsNone(decision['smokeynet'][0])
        v['yolo11n']['score'] = .20
        self.assertTrue(evaluate.decision(v,[[.50,b]],None)['assisted'][0])

    def test_first_interval_and_no_missing_history_credit(self):
        b = [.3,.3,.54,.56]
        h = dict(group_first=0,group_last=240,L=60,R=120)
        stamps = [0,60,120,180]
        def assess(values,interval):
            return evaluate.result(stamps,values,interval,2,b,[b])
        self.assertTrue(assess([False,False,True,True],h)['clean_timed_position'])
        self.assertFalse(assess([None,False,True,True],h)['clean_timed_position'])
        self.assertFalse(assess([False,False,True,True],dict(h,L=0))['clean_timed_position'])
        self.assertFalse(assess([False,True,True,True],h)['clean_timed_position'])
        self.assertFalse(assess([False,False,None,True],h)['known'])

    def test_missing_references_and_multiple_annotations(self):
        b = [.3,.3,.54,.56]
        self.assertIsNone(places.overlap(b,[]))
        self.assertEqual(places.overlap(b,[[0,0,.1,.1],b]),1)

    def test_selection_has_no_earlier_group_or_late_smoke(self):
        frames = [dict(epoch=t) for t in (0,60,360,420,480,540,600)]
        human = dict(group_first=360,group_last=600,R=420,L=360)
        table = dict(role='onset',frames=frames,human=human),frames,None
        self.assertEqual(trial.selection(table),[2,3,4])
        self.assertEqual(trial.selection((dict(role='no_smoke'),frames,None)),list(range(7)))

    def test_report_escapes_markup_and_preserves_original(self):
        self.assertNotIn('</script><fake>',fire_early_view.render([dict(camera='</script><fake>')]))
        with TemporaryDirectory() as name:
            p = Path(name).resolve();(p/'frames').mkdir();(p/'out').mkdir()
            data = b'fixture'
            (p/'frames/f.jpg').write_bytes(data)
            ref = dict(file='f.jpg',sha256=sha256(data).hexdigest())
            shot = fire_early_view.photo(p,p/'out',ref,0)
            f = p/'out'/Path(shot['file']).name
            self.assertEqual(f.read_bytes(),data)
            f.write_bytes(b'changed')
            with self.assertRaises(ValueError):
                fire_early_view.photo(p,p/'out',ref,0)

    def test_earlier_views_use_only_same_group_before_first_visible(self):
        clock = dict(R=120)
        times = [0, 60, 120]
        votes = [dict(yolo11n=dict(score=p), temporal=dict(secondary=.3,response=False))
                 for p in (.2,.15,.4)]
        region = [.3,.3,.54,.56]
        proposals = [dict(boxes=[[.55,region]])]*2
        earlier = fire_early_view.earlier_output(clock,times,[1,2],votes,proposals)
        self.assertEqual(earlier,{'full':(1,region)})
        votes[1]['temporal']['response'] = True
        self.assertEqual(fire_early_view.earlier_output(clock,times,[0,1],votes,proposals),{})

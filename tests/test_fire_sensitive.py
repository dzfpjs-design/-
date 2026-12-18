"""Retrospective detector comparisons must preserve failed and duplicate views."""
from importlib.util import find_spec
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless

VISION = all(find_spec(k) for k in ('cv2','numpy','onnxruntime'))
if VISION:
    from scripts import fire_sensitive as detector, fire_sensitive_audit as audit

BOX = [.3,.4,.5,.6]
ALONGSIDE = [.1,.4,.2,.6]


@skipUnless(VISION, 'Requires the CPU vision environment')
class TestSensitive(TestCase):
    def test_prediction_order_and_geometry(self):
        frames = [dict(digest='a'),dict(digest='b')]
        rows = [dict(key='a',box=BOX,score=.9),dict(key='b',box=None,score=0.)]
        detector.check(frames,rows)
        for bad in (rows[::-1],rows[:1],rows*2):
            with self.assertRaises(ValueError):
                detector.check(frames,bad)
        for edit in (dict(score=float('nan')),dict(score=-.01),dict(box=[0,0,1,1.1]),
                     dict(box=[1,.3,1,.4]),dict(box=[.3,.4,.5,float('nan')])):
            with self.assertRaises(ValueError):
                detector.check(frames,[dict(rows[0],**edit),rows[1]])

    def test_resume_rejects_new_plan_or_altered_score(self):
        frames = [dict(digest='original')]
        pred = [dict(key='original',score=.45,box=BOX)]
        with TemporaryDirectory() as folder:
            path = Path(folder)/'scores.json'
            detector.save(path,'old',pred)
            self.assertEqual(detector.load(path,'old',frames),pred)
            with self.assertRaises(ValueError):
                detector.load(path,'new',frames)
            data = json.loads(path.read_bytes())
            data['rows'][0]['score'] = .95
            path.write_bytes(detector.encode(data))
            with self.assertRaises(ValueError):
                detector.load(path,'old',frames)

    def test_weights_checked_before_unpacking(self):
        with TemporaryDirectory() as folder:
            path = Path(folder)/'wrong.tar.gz'
            path.write_bytes(b'invalid')
            with self.assertRaisesRegex(ValueError,'length'):
                detector.weights(path)
            with path.open('ab') as f:
                f.truncate(32605576)
            with self.assertRaisesRegex(ValueError,'Mismatched'):
                detector.weights(path)

    def test_marked_views_do_not_count_wrong_place_or_negative_frames_as_hits(self):
        def row(group,box,truth=True):
            return dict(group=group,reported=box,truth=[BOX] if truth else [])
        result = audit.marked([row(1,BOX),row(1,BOX),row(2,ALONGSIDE),
                               row(3,None),row(4,BOX,False),row(5,None,False)])
        self.assertEqual(result,dict(frames=4,views=3,triggered=2,located=1,hit_frames=2,
                                     empty=2,empty_with_box=1))

    def test_per_view_burden_uses_fixed_gap_and_retains_gaps(self):
        def row(group,stamp,reported=BOX):
            return dict(group=group,stamp=stamp,base=None,reported=reported)
        data = [row('a',0),row('a',300),row('a',600,None),row('a',601),row('b',601)]
        self.assertEqual(audit.response(data),dict(frames=5,episodes=3,triggered=4,
                                                   longest=300,times=[0,300,601,601]))

    @skipUnless(os.getenv('GA_FIRE_RESEARCH'),'Needs frozen replay ledgers')
    def test_locked_exposures(self):
        root = Path(os.environ['GA_FIRE_RESEARCH']).resolve()
        home = root/detector.HOME
        expected = json.loads(detector.maps.checked(home/'summary.json',
            '68e8ea0efa072b3037c33e4fe567a1087f4fc545e18f6e5587081f89603dc358'))
        detector.weights(home/'sensitive-cpu.tar.gz')
        data = audit.run(root)
        self.assertEqual(data,expected)
        self.assertEqual(data['frames'],11245)
        self.assertEqual(data['fixed']['ihvy-n']['sensitive']['triggered'],224)
        self.assertEqual(data['archive']['union']['strict_no_prior'],2)
        self.assertEqual(data['foreign']['unmatched']['sensitive']['located'],15)

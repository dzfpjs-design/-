"""Boundary and exclusion controls for the opened video and still-image groups."""
from datetime import datetime, timedelta
from importlib.util import find_spec
from unittest import TestCase, skipUnless
from unittest.mock import patch

VISION = all(find_spec(m) for m in ('cv2','PIL','numpy'))
if VISION:
    from scripts.fire_watch_onset import boundary
    from scripts import fire_watch_unseen_pairs as pairs


def camera(seconds, pan=0, zoom=1, opened=False):
    stamp = (datetime(2024,1,1)+timedelta(seconds=seconds)).isoformat()
    return None,(stamp,f'{pan}/1/{zoom}'),opened


def selection(frames, labels=None, prior=(), first=500, thumb=800):
    with patch.object(pairs,'choose',return_value=({'seen':{'indices':prior}},{})):
        return list(pairs.select(dict(frames=frames,labels=labels or {},first=first,
                                      thumb=thumb,delta=1)))


def frame(index, stamp, *, alarm=False, iou=0, fast=False):
    box = [.1,.1,.3,.3]
    return dict(index=index,stamp=stamp,alarm=alarm,box=box,marks=[box] if iou else [],
                aux=False,fast=fast,iou=iou,aux_iou=0)


@skipUnless(VISION,'Requires camera processing environment')
class CameraIntervals(TestCase):
    def test_seen_frame_and_missing_clock_are_not_bridged(self):
        frames = [camera(i) for i in range(14)]
        frames[2] = camera(2,opened=True)
        frames[4] = (None,None,False)
        frames[6] = camera(7)
        self.assertEqual([x[0] for x in selection(frames,prior=[9],thumb=13)],[1,11])
        self.assertEqual(selection(frames,first=0),[])

    def test_long_pan_is_a_control_only_and_offsets_must_all_be_marked(self):
        frames = [camera(0),camera(1),camera(3),camera(7,1),camera(9,1,2),camera(16,2)]
        labels = {i:[True] for i in range(1,5)}
        self.assertEqual(selection(frames,labels),[(1,1000,'fixed',False),(2,2000,'fixed',False),
            (3,4000,'pan',True),(4,2000,'zoom',True)])

    def test_early_alarm_does_not_become_a_hit_from_future_geometry(self):
        result = boundary([frame(0,0,alarm=True),frame(1,1),frame(2,3,alarm=True,iou=.9)],
                          dict(left=1,right=3))
        self.assertTrue(result['primary'] and result['early'])
        self.assertFalse(result['matched'] or result['timely'])
        result = boundary([frame(0,1,alarm=True),frame(1,3,alarm=True,iou=.8)],
                          dict(left=1,right=3))
        self.assertTrue(result['early_center_in_later_mark'])
        self.assertFalse(result['timely'])

    def test_later_correct_location_and_inclusive_deadline_from_last_clear(self):
        first = [frame(0,10),frame(1,15,alarm=True,iou=.49)]
        for stamp in (70,71):
            result = boundary(first+[frame(2,stamp,alarm=True,iou=.5)],dict(left=10,right=15))
            self.assertFalse(result['short'] or result['primary'])
            self.assertEqual(result['timely'],stamp==70)

    def test_non_adjacent_or_indeterminate_timing_is_rejected(self):
        for index,stamp in ((2,2),(1,0),(1,61)):
            with self.assertRaises(ValueError):
                boundary([frame(0,0),frame(index,stamp)],dict(left=0,right=stamp))

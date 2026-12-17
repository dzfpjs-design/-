"""Offline evidence must not be confused with verified ignition identity."""
from importlib.util import find_spec
import unittest

READY=bool(find_spec('PIL') and find_spec('numpy'))
if READY:
    from scripts.fire_track_truth import assemble, chain, concurrent, edge, locate, rectangle


LEFT=[.1,.4,.2,.5]
RIGHT=[.6,.4,.7,.5]
LANES=((.05,.24),(.55,.73))


def shot(t,boxes,**kw):
    return dict(dict(stamp=t,group='north',site='hill',pool='concurrent',
                     size=[100,80],digest=f'{t}',boxes=boxes),**kw)


@unittest.skipUnless(READY,'Smoke evaluation dependencies required')
class TrackingLabels(unittest.TestCase):
    def test_foreign_frames_and_identical_frames_fail_closed(self):
        a,b,c=[shot(t,[LEFT]) for t in (0,60,120)]
        for broken in (dict(a,site='A'),dict(a,group='west'),dict(a,size=[100,90]),
                       dict(a,digest=b['digest']),dict(a,stamp=60),dict(a,stamp=70)):
            with self.assertRaises(ValueError):
                edge(broken,0,b,0,True,'proxy',c)
        with self.assertRaises(ValueError):
            assemble([a,dict(a,digest='second')])

    def test_crossing_disappearance_or_duplicate_region_never_becomes_a_negative(self):
        for boxes in ([LEFT],[LEFT,LEFT],[[.1,.1,.41,.3],[.4,.1,.82,.5]]):
            with self.assertRaises(ValueError):
                locate(shot(0,boxes),((.1,.35),(.5,.75)))
        for box in ([0,0,0,1], [0,float('nan'),1,1],[-1,0,1,1], [0,0,1]):
            with self.assertRaises(ValueError):
                rectangle(box)

    def test_order_swapped_same_visible_column_and_cross_column(self):
        frames=[shot(0,[LEFT,RIGHT]),shot(60,[RIGHT,LEFT]),shot(120,[LEFT,RIGHT])]
        pairs=list(concurrent(frames,LANES))
        self.assertEqual(len(pairs),8)
        self.assertEqual(sum(x['same_plume'] for x in pairs),4)
        for pair in pairs:
            self.assertIsNone(pair['same_fire'])
            self.assertEqual(pair['dt'],60)
            self.assertNotIn(pair['witness'],[pair['a']['digest'],pair['b']['digest']])
            self.assertEqual(pair['same_plume'],pair['a']['box']==pair['b']['box'])
            self.assertEqual(pair['same_plume'],pair['a']['index']!=pair['b']['index'])

    def test_clock_proximity_alone_is_not_support(self):
        a,b,c=[shot(t,[LEFT]) for t in (0,60,120)]
        self.assertTrue(chain([a,b,c]))
        for broken in (dict(c,boxes=[]),dict(c,boxes=[RIGHT]),dict(c,boxes=[RIGHT,LEFT]),
                       dict(c,stamp=140),dict(c,stamp=60)):
            self.assertFalse(chain([a,b,broken]))
        self.assertFalse(chain([a,b]))
        with self.assertRaises(ValueError):
            list(concurrent([a,b],LANES))

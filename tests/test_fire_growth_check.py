"""The reviewer must not create a location, ignore missing coverage, or use future frames."""
from importlib.util import find_spec
from types import SimpleNamespace
from unittest import TestCase, skipUnless

VISION = all(find_spec(name) is not None for name in ('cv2','numpy'))
if VISION:
    import numpy as np
    from scripts.fire_growth_check import Confirmation, diffuse
    from scripts.fire_growth_models import combine
    from scripts.fire_growth_report import compare, evaluate, render


@skipUnless(VISION, 'Requires local vision runtime')
class Check(TestCase):
    def setUp(self):
        self.base = np.full((360,640),110,np.float32)
        self.point = (150,120)
        self.checker = Confirmation()

    def feed(self, t, value, *, dx=0, hit=True, reset=None):
        c = SimpleNamespace(history=[(x,self.base) for x in (t-36000,t-18000,t)],
                            last=SimpleNamespace(pixels_sha256=value),at=t,lanes=['long'])
        r = dict(long=dict(box=[.1,.1,.2,.2],reference_ms=t-36000,point=[150+dx,120]) if hit else {})
        if reset:
            r['reset']=reset
        return self.checker.apply(c,r)

    def test_contrast_and_transient_changes_at_reference(self):
        previous = self.base.copy()
        previous[:,150:]+=90
        history = [(10,previous),(11,self.base),(12,self.base),(13,self.base)]
        self.assertEqual(diffuse(history,10,self.point),'contrast')
        self.assertEqual(diffuse(history,11,self.point),'diffuse')
        self.assertEqual(diffuse(history,12,self.point),'change')
        self.assertEqual(diffuse(history,11,(1,1)),'bounds')
        previous[90:150,120:185]=np.nan
        self.assertEqual(diffuse(history,10,self.point),'bounds')

    def test_same_point_must_persist_no_carry_across_missing_or_new_source(self):
        self.assertEqual(self.feed(40000,'a')['long'],'pending')
        self.assertEqual(self.feed(43999,'b')['long'],'pending')
        self.assertEqual(self.feed(46000,'c')['long'],'accepted')
        self.assertEqual(self.feed(48000,'d',dx=9)['long'],'pending')
        self.assertEqual(self.feed(50000,'e',hit=False),{})
        self.assertEqual(self.feed(54000,'f',dx=9)['long'],'pending')
        self.assertEqual(self.feed(58000,'g',dx=9,reset='source')['long'],'pending')

    def test_nonconsecutive_loop_quarantines_until_reference_has_expired(self):
        self.feed(40000,'a')
        self.feed(42000,'b')
        self.assertEqual(self.feed(44000,'a'),dict(repeated=True))
        for t in range(48000,109001,4000):
            self.assertEqual(self.feed(t,t),dict(repeated=True))
        self.assertEqual(self.feed(110000,'x')['long'],'pending')
        self.assertEqual(self.feed(114000,'y')['long'],'accepted')


@skipUnless(VISION, 'Requires local vision runtime')
class Score(TestCase):
    def setUp(self):
        self.a,self.b = [.1,.1,.2,.2],[.5,.5,.7,.7]

    def test_unknown_and_empty_intervals_do_not_count_as_correct_negatives(self):
        self.assertEqual(evaluate([0,1000],[None,None],None,0),dict(count=0))
        self.assertEqual(evaluate([0],[self.a],[[[]]],0),dict(count=1))
        with self.assertRaises(ValueError):
            evaluate([0],[self.a],[[[],[self.a]]],1)

    def test_center_is_not_a_correct_box_and_late_is_not_early(self):
        c=[0,0,.4,.4]
        stats=evaluate([0,2000,62000,62001],[self.a,self.a,self.a,self.b],
                       [[[],[c]],[[c],[c]],[[self.a],[self.b]],[[self.b],[self.b]]],1)
        first,second=stats['offsets']
        self.assertEqual((first['earlier'],first['centers'],first['overlap']),(1,3,2))
        self.assertFalse(first['first_is_correct'])
        self.assertTrue(first['within'])
        self.assertEqual(first['first_ms'],60000)
        self.assertEqual(second['first_ms'],62001)
        self.assertFalse(second['within'])

    def test_confirmed_location_cannot_replace_detector_or_swap_images(self):
        rows = [dict(sha=i,i=i,t_ms=i*1000,decision=dict(long=dict(box=self.a))) for i in range(3)]
        checked = [dict(r,results=dict(long='accepted')) for r in rows]
        inputs = [(0,.50,self.b,.8,self.a),(1,.1,self.a,.5,self.b),(2,.1,self.b,.1,self.b)]
        paths=combine(inputs,rows,checked)
        self.assertEqual(paths['dual'],[self.b,self.b,None])
        self.assertEqual(paths['extended'],[self.b,self.b,self.a])
        with self.assertRaises(ValueError):
            combine(inputs,rows,list(reversed(checked)))

    def test_no_invented_coverage_or_recovered_position(self):
        row=dict(i=0,t_ms=1000,sha='a',decision=dict(long=dict(state='warming')))
        result=dict(row,results={},compute_us=100)
        self.assertEqual(sum(compare([row],[result],None,0)['searched'].values()),0)
        with self.assertRaises(ValueError):
            compare([row],[dict(result,results=dict(long='accepted'))],None,0)
        with self.assertRaises(ValueError):
            compare([dict(row,decision=dict(long=dict(reference_ms=1001)))],[result],None,0)

    def test_text_cannot_inject_markup_in_private_view(self):
        self.assertNotIn('</script><img', render([dict(title='</script><img>')]))

"""Offsets, time of availability and queue pressure must not create extra detections."""
from copy import deepcopy
from unittest import TestCase

from scripts.fire_watch_audit import analyze, collect, recover, reason

A = [.2,.2,.4,.4]
B = [.5,.5,.6,.6]


def row(*, state='located', box=A, delay=500):
    result = dict(visibility='detail', follow_up=False, alarm=False, category='weak',
                  smoke_probability=.22, secondary_score=.01, box=A, secondary_box=B)
    return dict(result=result, latency_ms=5,
                review=dict(state=state, box=box if state=='located' else None, total_ms=delay))


def evaluate(*items):
    frames = [dict(t_ms=t,labels=labels) for t,labels,_ in items]
    return analyze(dict(kind='onset', frames=frames, delta=len(frames[0]['labels'])-1),
                   [x for _,_,x in items], [A]*len(items))


class Audit(TestCase):
    def test_ready_is_not_capture_and_matching_requires_same_offset(self):
        start = [[dict(box=B)],[dict(box=B)]]
        middle = [[dict(box=A)],[dict(box=B)]]
        last = [[dict(box=B)],[dict(box=A)]]
        measured = evaluate((0,start,row()),(59900,middle,row()),(59995,last,row(delay=5)))
        total = collect([measured])['paths']
        self.assertEqual(total['with_review']['sampled_minute'],[1,1])
        self.assertEqual(total['with_review']['ready_minute'],[0,1])
        self.assertEqual(total['with_review']['matches'],[1,1])
        self.assertNotIn('ready_minute',total['rapid_all'])

    def test_unknown_is_not_negative_and_prior_exposure_is_explicit(self):
        unknown = evaluate((0,[[]],row()))
        self.assertEqual(collect([unknown])['paths']['existing'],dict(frames=0,annotated=0))
        shifted = evaluate((0,[[]],row()),(20,[[dict(box=A)]],row()))
        paths = collect([unknown,shifted])['paths']['with_review']
        self.assertEqual((paths['annotated'], paths['sampled_minute'], paths['no_early']), (1,[1,1],[0,0]))

    def test_late_offline_location_never_fills_timed_results(self):
        skipped = row(state='saturated')
        scores = collect([evaluate((0,[[dict(box=A)]],skipped))])['paths']
        self.assertEqual(scores['with_review']['any'],[0,0])
        self.assertEqual(scores['eligible_missed']['any'],[1,1])
        self.assertEqual(scores['lost_to_capacity']['any'],[1,1])
        for patch,expected in ((dict(view_changed=True),'quality'),(dict(visibility='limited'),'quality'),
                               (dict(box=[0,0,1,1]),'no_small_box'),(dict(secondary_score=.9),'already_located')):
            attempt = deepcopy(skipped)
            attempt['result'].update(patch)
            self.assertEqual(reason(attempt['result']),expected)
            self.assertEqual(collect([evaluate((0,[[dict(box=A)]],attempt))])['paths']['eligible_missed']['any'],[0,0])

    def test_recovered_frames_are_bound_by_order_and_bytes(self):
        frames = [dict(sha256=x) for x in 'abc']
        rows = [row(),row(state='saturated'),row(state='not_requested')]
        self.assertEqual(recover(frames,rows,dict(photos=['b','c'],boxes=[B,None])),[A,B,None])
        for photos, boxes in ((['b','c'],[A]),(['c','b'],[A,B]),(['b','c'],[[2,2,2,3],B])):
            with self.assertRaises(ValueError):
                recover(frames,rows,dict(photos=photos,boxes=boxes))

    def test_negative_service_time_rejected(self):
        with self.assertRaises(ValueError):
            evaluate((0,[[]],row(delay=1)))

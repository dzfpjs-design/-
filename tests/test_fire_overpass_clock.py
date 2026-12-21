"""Timing-only selection and independent predecessor checks on synthetic frames."""
from datetime import datetime, timedelta, timezone
from importlib.util import find_spec
from unittest import TestCase, skipUnless
from unittest.mock import patch

if find_spec('shapely'):
    from scripts import fire_overpass_clock as clock, fire_overpass_clock_review as review

SLOT = datetime(2024, 2, 8, 14, 30, tzinfo=timezone.utc)
POLAR = (SLOT+timedelta(minutes=3)).isoformat()
PIXEL = [3015,4740]


def pair(a,b):
    return [(datetime.fromisoformat(POLAR)+timedelta(seconds=t)).isoformat() for t in (a,b)]


def frame(seconds, hot=False):
    a,b = pair(seconds,seconds+.5)
    return dict(observed_at=a,observed13_at=b,pixel=PIXEL,quality='usable',daylight='night',
                bt07_k=305,bt13_k=284,delta_k=21,excess07_k=3,excess_delta_k=3,
                background_count=96,anomaly=hot)


@skipUnless(find_spec('shapely'), 'Needs satellite research dependencies')
class TestClock(TestCase):
    def test_minimax_over_both_bands_and_earlier_tie(self):
        self.assertEqual(clock.choose(POLAR,pair(330,331),pair(-270,-269)), 'previous')
        self.assertEqual(clock.choose(POLAR,pair(330,331),pair(-271,-270)), 'previous')
        self.assertEqual(clock.choose(POLAR,pair(330,331),pair(-271.001,-270)), 'current')

    def test_full_minute_without_rounding(self):
        self.assertEqual(clock.choose(POLAR,pair(359,360),None),'current')
        self.assertEqual(clock.choose(POLAR,None,pair(-300,-299)),'previous')
        self.assertIsNone(clock.choose(POLAR,pair(359,360.000001),pair(-300.000001,-300)))
        self.assertEqual(clock.choose(POLAR,pair(365.6,366.2),pair(-234.4,-233.8)), 'previous')

    def test_no_clock_fabrication(self):
        self.assertIsNone(clock.clocks({'observed_at':POLAR},SLOT))
        self.assertIsNone(clock.choose(POLAR,None,None))
        with self.assertRaises(ValueError):
            clock.clocks(frame(-234),SLOT)
        with self.assertRaises(ValueError):
            clock.clocks(dict(frame(320),observed13_at=POLAR),SLOT)
        with self.assertRaises(ValueError):
            clock.choose('2024-02-08T14:33:01+00:00',None,None)

    def test_wrong_control_row_or_unequal_clocks_rejected(self):
        def mock(x, y, delay):
            key = clock.digest(f'{SLOT.isoformat()}/{x}/{y}'.encode())
            loc = dict(pixel=[x,y],lat=clock.fire_hsd._coordinates(x,y)[0],
                       lon=clock.fire_hsd._coordinates(x,y)[1])
            row = dict(key=key,current=frame(delay),previous=frame(-234))
            return loc,{key:row}

        target,raw = mock(*PIXEL,365)
        case = dict(target,slot=SLOT.isoformat(),polar=POLAR,segment=9)
        for y,delay in [(4741,365),(4740,363)]:
            control,other = mock(3021,y,delay)
            with self.assertRaises(ValueError):
                clock.select([dict(case,control=control)],raw|other,set())

    def test_switched_frame_never_supports_itself(self):
        picked = frame(-234)
        self.assertEqual(review.score(picked,picked,POLAR,PIXEL),
                         dict(eligible=True,paired=False,primary=False,repeat=None))
        support = frame(-834)
        self.assertTrue(review.score(picked,support,POLAR,PIXEL)['repeat'])
        self.assertIsNone(review.score(picked,{},POLAR,PIXEL)['repeat'])
        self.assertIsNone(review.score(picked,dict(support,daylight='day'),POLAR,PIXEL)['repeat'])
        self.assertIsNone(review.score(picked,dict(support,observed13_at=POLAR),POLAR,PIXEL)['repeat'])

    def test_same_times_ignore_brightness_and_never_replace_selected_cloud(self):
        x,y = PIXEL
        lat,lon = clock.fire_hsd._coordinates(x,y)
        case = dict(slot=SLOT.isoformat(),polar=POLAR,pixel=PIXEL,lat=lat,lon=lon,segment=9)
        key = clock.digest(f'{case["slot"]}/{x}/{y}'.encode())
        raw = dict(key=key,current=frame(333,True),previous=frame(-267))
        plan,urls = clock.select([case],{key:raw},set())
        self.assertEqual(plan[key]['selected'],'previous')
        self.assertIn('2024-02-08T14:10:00',plan[key]['extra'])
        self.assertEqual(len(urls),2)
        raw['previous'].update(quality='possibly_obscured',bt07_k=None)
        self.assertEqual((plan,urls),clock.select([case],{key:raw},set()))
        ref = dict(case,event='event',tag='wildfire',eligible=True,primary=True,paired=False,repeat=True)
        with patch.object(review,'lookback',return_value={}):
            record = review.trace(plan[key],raw,ref,None,None)
        self.assertFalse(record['new']['eligible'])
        self.assertIsNone(record['new']['primary'])

    def test_gap_classified_separately(self):
        result = dict(eligible=True,paired=True,primary=False,repeat=False)
        records = [dict(selected='previous',current_missing=b,old=result,new=result) for b in (True,False)]
        measured = review.stats(records)
        self.assertEqual((measured['from_gap'],measured['moved'],measured['missing_clock']),(1,1,1))

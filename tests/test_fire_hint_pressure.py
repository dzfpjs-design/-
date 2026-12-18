from fractions import Fraction
from unittest import TestCase
from scripts.fire_hint_pressure import profile


class HintPressure(TestCase):
    def simulate(self, delta, stable=True, *, primary=.1, secondary=.3, dx=.02):
        rows = [dict(pts=10,primary=primary,secondary=secondary,box=[0,0,.8,.8],
                     secondary_box=[.1,.1,.2,.2]),
                dict(pts=10+delta,primary=.1,secondary=.15,box=None,
                     secondary_box=[.1+dx,.1,.2+dx,.2])]
        return profile(rows,Fraction(1,1000),range(2),lambda a,b:stable)

    def test_exposure_boundaries_and_triggers(self):
        for tick in (2000,6000):
            result = self.simulate(tick)
            self.assertEqual(result['first'],dict(pair=1,prior=0))
            self.assertEqual(result['counts']['additional_or_earlier'],1)
        for result in (self.simulate(1999),self.simulate(6001), self.simulate(2001,False),
                       self.simulate(2300,dx=0),self.simulate(2200,secondary=.5),
                       self.simulate(2200,primary=.5)):
            self.assertNotIn('pair',result['first'])
        r = self.simulate(3000,primary=.2)
        self.assertEqual(r['first']['cue'],0)
        self.assertNotIn('additional_or_earlier',r['counts'])
        self.assertEqual(r['counts']['without_wide_lost'],1)
        for invalid in (None,-.1,float('nan')):
            with self.assertRaises(ValueError):
                self.simulate(2000,primary=invalid)
        with self.assertRaises(ValueError):
            self.simulate(0)

    def test_primary_survives_any_area_and_broad_cues_may_lead_alarm(self):
        broad = dict(pts=0,primary=.22,secondary=0.,box=[0,0,.9,.9],secondary_box=None)
        alarm = dict(broad,primary=.5)
        late = profile([broad,dict(alarm,pts=100)],Fraction(1,10),[0,1],None)
        self.assertEqual(late['counts']['without_wide_later'],1)
        only = profile([alarm],Fraction(1,10),[0],None)
        self.assertEqual(only['first'],dict(alarm=0,cue=0))
        self.assertNotIn('without_wide_lost',only['counts'])
        self.assertNotIn('without_wide_later',only['counts'])

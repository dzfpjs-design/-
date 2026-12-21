"""Clock boundary and identity checks independent of the private data."""
from unittest import TestCase

from scripts import fire_incident_clock as clocks


def reading(t, yes=True, marked=False, camera='a', onset=0):
    return dict(camera=camera, epoch=t, response=dict(method=yes), marked=marked, archive_zero=onset)


class EventClockTest(TestCase):
    def test_boundary_and_unmarked_prior(self):
        rows = [reading(-2), reading(0,False), reading(60, True, True)]
        verdict = clocks.measure(rows, 0, 'method')
        self.assertEqual(verdict['before'], [-2])
        self.assertFalse(verdict['strict']['trigger'])
        self.assertIsNone(verdict['strict']['marked_trigger'])
        self.assertTrue(verdict['inclusive']['marked_trigger'])
        self.assertEqual(verdict['first_marked'], 60)

    def test_no_view_or_unscored_model_is_not_a_negative(self):
        verdict = clocks.measure([reading(-1), reading(61)], 0, 'method')
        self.assertIsNone(verdict['inclusive']['trigger'])
        self.assertEqual(verdict['strict']['largest_gap'], 60)
        missing = clocks.measure([reading(10, None, True)], 0, 'method')
        self.assertIsNone(missing['inclusive']['trigger'])
        self.assertIsNone(missing['inclusive']['marked_trigger'])

    def test_clock_crosses_60s_without_rounding_to_seconds(self):
        rows = [reading(59.999), reading(60.001)]
        verdict = clocks.measure(rows, 0, 'method')
        self.assertEqual(verdict['inclusive']['samples'], [59.999])
        self.assertEqual(verdict['first'], 59.999)

    def test_same_incident_cannot_restart_clock(self):
        rows = [reading(0,False,True), reading(67,True,True,'b',67)]
        event = dict(irwin='one', name='fire', dispatch='event', withheld=[],
                     discovery='1970-01-01T00:00:09+00:00',
                     views=[dict(group='a', onset=0),dict(group='b', onset=67)])
        group, a, b = clocks.evaluate([event], {'one':rows})
        self.assertEqual(group['measures']['shared']['method']['first'], 67)
        self.assertFalse(group['measures']['marked']['method']['inclusive']['trigger'])
        self.assertTrue(group['measures']['discovery']['method']['strict']['trigger'])
        self.assertTrue(b['measures']['archive']['method']['strict']['trigger'])
        self.assertIsNone(b['measures']['shared']['method']['strict']['trigger'])
        self.assertFalse(a['measures']['archive']['method']['strict']['trigger'])

    def test_no_source_mark_stays_unknown(self):
        rows = [reading(0)]
        event = dict(irwin='a', name='name', dispatch='id', withheld=[],
                     discovery='1970-01-01T00:00:00+00:00', views=[dict(group='a', onset=0)])
        table = clocks.evaluate([event], {'a':rows})
        self.assertIsNone(table[0]['measures']['marked'])

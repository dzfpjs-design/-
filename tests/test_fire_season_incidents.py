"""Time, direction, and evidence boundaries for the archive-only wildfire review."""
from datetime import timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
from unittest import TestCase, skipUnless

from scripts import fire_season_incidents as audit


CAMERA = dict(latitude=33., longitude=-117., match='published_view',
              azimuth_deg=355, horizontal_view_deg=90)


def incident(when, out=None):
    return dict(InitialLatitude=33.25, InitialLongitude=-117., IsValid=1, IrwinID='id',
                IncidentName='test', FireDiscoveryDateTime=int(when.timestamp()*1000),
                FireOutDateTime=int(out.timestamp()*1000) if out else None)


class Screening(TestCase):
    def test_local_daylight_time_and_exclusive_end(self):
        first, end = audit.interval('20261020', 6, 6)
        self.assertEqual(first.isoformat(), '2026-10-20T15:00:00-07:00')
        self.assertEqual(audit.classify(end, first, end), 'after')
        self.assertEqual(audit.classify(first, first, end), 'during')
        self.assertEqual(audit.classify(first-timedelta(days=7), first, end), 'previous_week')
        self.assertIsNone(audit.classify(first-timedelta(days=8), first, end))
        first, end = audit.interval('20261210', 1, 8)
        self.assertEqual(end.isoformat(), '2026-12-11T00:00:00-08:00')
        self.assertEqual(audit.classify(end, first, end), 'next_day')
        with self.assertRaises(ValueError):
            audit.interval('20261020', 6, 4)

    def test_wrapped_north_and_disagreement(self):
        location = audit.measure(CAMERA, dict(InitialLatitude=33.25, InitialLongitude=-117.))
        self.assertTrue(location['within'])
        self.assertAlmostEqual(location['distance_km'], 27.8, places=1)
        conflict = audit.measure(CAMERA, dict(InitialLatitude=32.9, InitialLongitude=-117.,
                                              mapLatitude=33.25, mapLongitude=-117.))
        self.assertFalse(conflict['within'])
        self.assertTrue(conflict['candidate'] and conflict['inconsistent'])
        self.assertIsNone(audit.measure(CAMERA, {})['bearing'])

    def test_reported_out_and_future_cannot_be_used_as_current_detection(self):
        start, end = audit.interval('20261208', 5, 6)
        week = start - timedelta(days=2)
        records = [incident(week, week+timedelta(hours=1)), incident(start), incident(end),
                   incident(week), incident(start+timedelta(days=1)), dict(incident(start), IsValid=0)]
        review = audit.screen(CAMERA, records, '20261208', 5, 6)
        self.assertEqual(review['review_count'], 2)
        self.assertEqual(len(review['records']), 5)
        self.assertEqual([x['phase'] for x in review['records'] if x['review']],
                         ['during', 'previous_week'])

    def test_incomplete_registry_rejected(self):
        for data in ({'features': []}, {'exceededTransferLimit': True, 'features': []},
                     {'error': {'code': 500}}):
            with self.assertRaises(ValueError):
                audit.check_events(data, 1)


@skipUnless(os.getenv('GA_FIRE_RESEARCH'), 'Requires original public metadata snapshots')
class FrozenSnapshot(TestCase):
    def test_regenerate_all_observations_without_remote_access(self):
        folder = Path(os.environ['GA_FIRE_RESEARCH']) / '季节值守/历史事件'
        src = (folder / 'sources.json').read_bytes()
        raw = (folder / 'screen.json').read_bytes()
        self.assertEqual(sha256(src).hexdigest(),
                         '56726ab0a1b6119d30435002ffee802b73414dde928904e8281f74f0be9b6973')
        self.assertEqual(sha256(raw).hexdigest(),
                         '20e83b1a4471d00efad5bfcb445182f1c3519ae8b4e6b60b18105facebfb301b')
        inputs, data = json.loads(src), json.loads(raw)
        self.assertEqual(data['source'], sha256(src).hexdigest())
        self.assertFalse(data['field_evidence'] or data['no_fire_labels'])
        events = audit.check_events(inputs['response'], inputs['count'])
        self.assertEqual(len(events), 1164)
        observations = data['observations']
        self.assertEqual(len(observations), 11)
        for stem, day, first, last in audit.OBSERVATIONS:
            k = stem + '-mobo-c'
            self.assertEqual(audit.screen(inputs['cameras'][k], events, day, first, last),
                             observations[k])
        self.assertEqual(observations['bl-e-mobo-c']['camera']['station'], 'bl2')
        reviews = [r for v in observations.values() for r in v['records'] if r['review']]
        self.assertEqual((len(reviews), sum(r['phase']=='during' for r in reviews)), (55, 6))
        new = next(r for r in observations['mg-w-mobo-c']['records'] if r['review'])
        self.assertEqual((new['name'], new['distance_km'], new['bearing']), ('BLACK', 5.81, 231.46))

    def test_match_by_incident_id_instead_of_shared_name(self):
        folder = Path(os.environ['GA_FIRE_RESEARCH']) / '季节值守/历史事件'
        source = json.loads((folder / 'sources.json').read_bytes())
        events = audit.check_events(source['response'], source['count'])
        groups = json.loads((folder / 'screen.json').read_bytes())['observations']
        raw = (folder / 'context.json').read_bytes()
        self.assertEqual(sha256(raw).hexdigest(),
                         '7fa60048db1a690957dd301149fb65d5dbf77f727410cea044d6bc18cbc0b2ac')
        ctx = json.loads(raw)
        self.assertEqual(len(ctx['records']['names']), 8)
        self.assertEqual(len(ctx['records']['county']), 1)
        self.assertEqual(ctx['site_sha'], source['site_sha'])
        info = audit.details(ctx, events, groups)
        self.assertEqual(info, json.loads((folder / 'details.json').read_bytes()))
        self.assertEqual(info['cameras']['bm-s-mobo-c']['distance_km'], .41)
        item = next(t for t in info['times'] if t['id'] == '2026-CACNF-003848')
        self.assertEqual(item['created'][:16], '2026-12-09T17:02')
        self.assertEqual(item['discovered'][:16], '2026-12-08T15:00')
        ctx['records']['in_slot'][0]['IrwinID'] = 'another-fire'
        with self.assertRaises(ValueError):
            audit.details(ctx, events, groups)

"""The camera archive, incident identities and spatial precision are separate claims."""
from copy import deepcopy
from datetime import datetime, timezone
import os
from pathlib import Path
import unittest

from scripts import fire_extra_incidents as audit


class IdentityTest(unittest.TestCase):
    def setUp(self):
        self.key = '00000000-0000-4000-8000-000000000001'
        self.ts = int(datetime(2022, 9, 1, 1, 2, tzinfo=timezone.utc).timestamp())  # August 31 locally
        self.v = dict(group='20220831-Border32fire-pi-e-mobo-c', camera='pi-e-mobo-c', site='pi',
                      day='20220831', incident='Border32fire', zero=self.ts,
                      frames=[dict(stamp=self.ts-60, t=-60), dict(stamp=self.ts+1, t=1)])
        self.lens = dict(match='published_view', latitude=34., longitude=-118.,
                         azimuth_deg=90, horizontal_view_deg=90)
        self.agency = dict(IrwinID='{'+self.key+'}', IncidentName='BORDER 32',
                           FireDiscoveryDateTime=self.ts*1000, IsValid=1, CpxID=None,
                           IncidentTypeCategory='WF', POOState='US-CA', UniqueFireIdentifier='2022-CAMVU-018864',
                           InitialLatitude=34., InitialLongitude=-117.9, mapLatitude=34., mapLongitude=-117.9)
        self.state = dict(OBJECTID=12, IRWINID=self.key, UNIT_ID='MVU', INC_NUM='00018864',
                          STATE='CA', OBJECTIVE=1, YEAR_=2022, FIRE_NAME='Border 32',
                          ALARM_DATE=(self.ts-25*3600-120)*1000, COMPLEX_NAME=None, COMPLEX_ID=None)
        self.bulletin = dict(Name='Border 32', day='20220831', Latitude=34., Longitude=-117.9,
                             epoch=self.ts+30, Url='public')
        self.rings = {12: [[[-117.91, 33.99], [-117.89, 33.99], [-117.89, 34.01],
                            [-117.91, 34.01], [-117.91, 33.99]]]}

    def result(self, additional=None, alternate=None):
        records = [self.agency, *(additional or [])]
        entry = audit.view(self.v)
        view, = audit.resolve([entry], records, {entry['view']: self.lens})
        return audit.classify(view, {audit.frap.incident_id(v['IrwinID']): v for v in records},
                              {12: self.state}, self.rings, [self.bulletin], self.lens, alternate)

    def test_utc_rollover_and_numeric_suffix(self):
        self.assertTrue(self.result()['strict'])
        self.agency['IncidentName'] = 'BORDER'
        self.assertIsNone(self.result()['matched_irwin'])
        self.v['frames'][0]['stamp'] += 1
        with self.assertRaisesRegex(ValueError, 'clock'):
            audit.view(self.v)

    def test_distinguish_geometric_quality_from_identity(self):
        self.agency['InitialLongitude'] = -117.88
        result = self.result()
        self.assertIn('initial_not_inside', result['issues'])
        self.assertFalse(result['strict'])
        self.assertTrue(result['corroborated'])
        self.assertEqual(result['matched_irwin'], self.key)
        self.state['INC_NUM'] = '18863'
        self.assertIn('dispatch_mismatch', self.result()['identity_issues'])
        self.assertFalse(self.result()['corroborated'])

    def test_event_count_is_not_the_number_of_images_or_cameras(self):
        witness = self.result()
        views = {'east': witness, 'south': deepcopy(witness)}
        groups = audit.grouped(views, 'strict')
        self.assertEqual(list(groups), [self.key])
        self.assertEqual(groups[self.key]['groups'], ['east', 'south'])
        views['south']['day'] = '20220901'
        with self.assertRaisesRegex(ValueError, 'Conflicting day'):
            audit.grouped(views, 'strict')

    def test_other_events_and_multiple_names(self):
        second = dict(self.agency, IrwinID='00000000-0000-4000-8000-000000000002',
                      UniqueFireIdentifier='2022-CAMVU-018865')
        self.assertIsNone(self.result([second])['matched_irwin'])
        second['IncidentName'] = 'Hill'
        match = self.result([second])
        self.assertTrue(match['matched_irwin'])
        self.assertFalse(match['corroborated'])
        self.assertIn('other_fires_in_view', match['identity_issues'])

    def test_conflicting_onsets_and_complex_members(self):
        self.assertTrue(self.result(alternate=dict(delta_seconds=59))['corroborated'])
        self.assertFalse(self.result(alternate=dict(delta_seconds=6000))['corroborated'])
        self.state['COMPLEX_NAME'] = 'Example'
        self.assertFalse(self.result()['corroborated'])
        self.agency['CpxID'] = 'parent'
        self.assertIsNone(self.result()['matched_irwin'])

    def test_wrong_direction_or_unknown_camera(self):
        self.lens['azimuth_deg'] = 270
        self.assertIsNone(self.result()['matched_irwin'])
        self.lens.update(azimuth_deg=90, match='unknown')
        self.assertIsNone(self.result()['matched_irwin'])

    @unittest.skipUnless(os.getenv('GA_FIRE_EXTRA_ROOT'), 'Requires sealed public archives')
    def test_replay_snapshot_without_predictions(self):
        root = Path(os.environ['GA_FIRE_EXTRA_ROOT'])
        observed = audit.check_plan(root)
        pin = '28350f6e863a8a487ec6e58df92599539e11107808e79d7e734105bf3b88f897'
        frozen = audit.frap.verify((root/'独立首烟时序-1219/official/identity.json').read_bytes(), pin)
        self.assertEqual(observed, frozen)
        self.assertEqual(len(observed['views']), 42)
        self.assertEqual(len(observed['matched_events']), 12)
        self.assertEqual(sorted(len(v['groups']) for v in observed['corroborated_events'].values()), [1, 1, 2])
        self.assertFalse(observed['events'])

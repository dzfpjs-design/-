"""Source, independence, and missing-observation tests for the Queensland study."""
from collections import Counter
from datetime import datetime,timedelta,timezone
from importlib.util import find_spec
import os
from pathlib import Path
import unittest

from scripts import fire_qld_catalog as registry

ROOT = os.getenv('GA_FIRE_QPWS')
GEO = find_spec('shapely') is not None
if GEO:
    from shapely.geometry import box
    from scripts import fire_qld_polar as polar, fire_qld_panels as panels
    from scripts import fire_qld_trial as trial, fire_qld_cloud as cloud


class Archive(unittest.TestCase):
    def test_partial_response_and_duplicate_geometry_rejected(self):
        row = {k:None for k in registry.FIELDS.split(',')}
        row.update(objectid=1,outyear=2023)
        feature = dict(type='Feature',id=1,properties=row)
        data = dict(type='FeatureCollection',features=[feature])
        registry.check_page(data,[1])
        for broken,ids in [(dict(data,exceededTransferLimit=True),[1]),(data,[2]),
                           (dict(data,features=[feature,feature]),[1,2]),(data,[1,2])]:
            with self.assertRaises(ValueError):
                registry.check_page(broken,ids)


@unittest.skipUnless(GEO,'Needs the geospatial analysis environment')
class Selection(unittest.TestCase):
    def test_clock_intersection_and_uncertain_nearby_fires(self):
        t = datetime(2024,1,1,tzinfo=timezone.utc)
        start = int(t.timestamp())*1000
        entry = dict(ignitiondate=start,outdate=start+12*3600_000)
        window = polar.window(entry)
        self.assertEqual(window,(t,t+timedelta(hours=2)))
        self.assertIsNone(polar.window(dict(entry,outdate=None)))
        self.assertTrue(polar.overlaps(window,None))
        self.assertTrue(polar.overlaps(window,(t+timedelta(hours=46),t+timedelta(hours=50))))
        self.assertFalse(polar.overlaps(window,(t+timedelta(hours=47),t+timedelta(hours=51))))
        rows=[(entry,box(140,-20,141,-19)),(dict(entry,outdate=None),box(141.01,-20,142,-19)),
              (entry,box(147,-20,148,-19))]
        self.assertEqual(polar.peers(rows)[2],{0:{1}})

    def test_perimeter_and_identity_guards(self):
        entry = dict(ignitiondate=1,outdate=86_400_000,label='A/NP/W/2022/001',
                     burnstatus='OUT',type='WF',area_ha=150)
        g = box(140,-20,141,-19)
        seen = Counter([polar.clean(entry['label'])])
        self.assertTrue(polar.eligible(entry,g,seen))
        for changes in [dict(type=None),dict(ignitiondate=60_000_000),dict(burnstatus='GOING'),
                        dict(area_ha=0),dict(outdate=None),dict(label='W/2022/001')]:
            self.assertFalse(polar.eligible(dict(entry,**changes),g,seen))
        seen.update([polar.clean(' a/np/w/2022/001 ')])
        self.assertFalse(polar.eligible(entry,g,seen))

    def test_missing_is_unknown_and_never_a_clean_negative(self):
        keys = dict.fromkeys(trial.study.RULES)
        missing = dict(quality='missing',pixel=None,anomaly=None)
        meta = dict(slot='2023-10-18T14:40:00+00:00',polar='2023-10-18T14:47:00+00:00')
        value = trial.compare(meta,dict(key='one',current=missing,previous=missing,decisions=keys))
        self.assertFalse(value['eligible'])
        self.assertFalse(value['paired'])
        for method in keys:
            self.assertIsNone(value[method])

    def test_reserved_year_not_scored_and_no_future_cloud(self):
        with self.assertRaises(ValueError):
            trial.cases(dict(items=[dict(slot='2024-01-01T12:00:00+00:00',year=2024,satellite='H09')]))
        with self.assertRaises(ValueError):
            cloud.stamp_key('2024-01-01T12:00:00+00:00')
        for part in (7,8):
            for year,month,expected in [(2025,11,'H08'),(2023,4,'H09')]:
                name,url = panels.band_file(datetime(year,month,1,tzinfo=timezone.utc),7,part)
                self.assertTrue(url.endswith('/'+name))
                self.assertTrue(name.startswith('HS_'+expected+'_') and f'_S{part:02}10.' in name)

    @unittest.skipUnless(ROOT,'Needs private source records')
    def test_real_split_and_complete_denominators(self):
        root = Path(ROOT)
        plan = registry.verified_json(root/'panels.json',cloud.PANELS)
        ref = registry.verified_json(root/'reference.json',panels.REFERENCE)
        rows = ref['cases']+ref['interference']
        self.assertEqual(len(rows),261)
        self.assertEqual(len({polar.clean(c['id']) for c in rows}),261)
        self.assertEqual(len({(c['year'],c['line']) for c in rows}),261)
        dev,hold = (plan['partitions'][k] for k in panels.STAGES)
        self.assertFalse(dev['files'].keys() & hold['files'].keys())
        self.assertFalse({c['id'] for c in dev['items']} & {c['id'] for c in hold['items']})
        self.assertEqual(sum(c['role']=='WF' for c in hold['items']),107)
        self.assertEqual(sum(c['role']=='WF' and not c.get('outside') for c in hold['items']),31)
        for group in (dev,hold):
            self.assertEqual(panels.sources(group['items']),group['files'])
        result = registry.verified_json(root/'results.json',cloud.RESULT)
        cleared = registry.verified_json(root/'cloud/postcheck.json',
            'e2a302ccb869a4d8f6b379e8de9f646e4bc3d838e0bd89311a05388f1040b91a')
        targets,meta = trial.cases(dev)
        self.assertEqual(len(targets),113)
        self.assertEqual(targets.keys(),result['records'].keys())
        self.assertEqual(targets.keys(),cleared['items'].keys())
        for data in (ref,plan,result,cleared):
            for k in polar.OFFLINE:
                self.assertIs(data[k],False)
        for key,row in result['records'].items():
            self.assertEqual(row['group'],meta[key]['group'])
            if not row['eligible']:
                self.assertIsNone(row['primary'])
            if row['primary'] is not True and not row['paired']:
                self.assertIsNone(row['repeat'])
        for group,counts in result['summary'].items():
            for method in trial.study.RULES:
                self.assertEqual(sum(counts[method].values()),counts['total'],group)

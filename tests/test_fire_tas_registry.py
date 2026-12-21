"""Scope, ambiguity, provenance and geometry in the offline Tasmania registry."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from scripts import fire_tas_registry as tas

DAY = 86400000
START = int(datetime(2025,2,3,tzinfo=timezone.utc).timestamp()*1000)
RING = [[145,-42],[145.4,-42],[145.4,-41.5],[145,-42]]


def row(key):
    return dict(FIRE_ID=key,INCD_NO=str(25000000+key),OBJECTID=key+10,FIRE_NAME='Hill '+str(key),
                INCD_START=START,INCD_END=START+2*DAY,IGN_DATE=START,FIRE_AR_HA=200.0,
                STATE='TAS (Tasmania)',FIRE_TYPE='Bushfire',IGN_SEASON=20242025,REVISION=2025,
                bbox=[145+key*.1,-42,145.01+key*.1,-41.99],vertices=4,parts=1,holes=0)


class Registry(TestCase):
    def test_ambiguous_or_missing_data_never_silently_repaired(self):
        rows = [row(i) for i in range(9)]
        rows[0]['INCD_NO'] = rows[1]['INCD_NO']
        rows[2]['INCD_NO'] = None
        rows[3]['INCD_NO'] = '250000004'
        rows[4]['INCD_END'] = None
        rows[5]['INCD_START'] += DAY
        rows[6]['FIRE_NAME'] = ' Hill  7  '
        prior = [x['INCD_NO'] for x in rows]
        summary = tas.annotate(rows)
        self.assertEqual([x['INCD_NO'] for x in rows],prior)
        self.assertEqual(summary['candidate'],1)
        self.assertEqual(summary['flags'],dict(repeated_number=2,no_incident=1,atypical_number=1,
                                                missing_date=1,different_dates=1,same_name_day=2))
        self.assertTrue(rows[8]['isolated'])
        self.assertTrue(all(x['status']=='awaiting_confirmation' for x in rows))

    def test_space_screen_is_day_sensitive_and_never_merges(self):
        a,b,c = (row(i) for i in range(3))
        b['bbox'] = [145.014,-42,145.02,-41.98]
        c.update(bbox=b['bbox'],INCD_START=START+3*DAY,INCD_END=START+4*DAY,IGN_DATE=START+3*DAY)
        summary = tas.annotate([a,b,c])
        self.assertEqual((summary['total'],summary['candidate'],summary['isolated']),(3,3,1))
        self.assertEqual((a['near'],b['near'],c['near']),([1],[0],[]))

    def test_date_and_name_conflicts(self):
        self.assertIn('missing_name',tas.flags(dict(row(1),FIRE_NAME='  ')))
        self.assertIn('date_precision',tas.flags(dict(row(1),IGN_DATE=START+1)))
        self.assertIn('season_mismatch',tas.flags(dict(row(1),IGN_SEASON=20232024)))
        self.assertIn('reversed_dates',tas.flags(dict(row(1),INCD_END=START-DAY)))

    def test_geometry_rejects_partial_rings_and_preserves_parts(self):
        hole = [[145.2,-41.9],[145.25,-41.9],[145.25,-41.92],[145.2,-41.9]]
        second = [[x+1,y] for x,y in RING]
        geo = dict(type='MultiPolygon',coordinates=[[RING,hole],[second]])
        self.assertEqual(tas.envelope(geo),dict(bbox=[145,-42,146.4,-41.5],vertices=12,holes=1,parts=2))
        for ring in [RING[:-1],RING+[[145,-41]],[[0,0]]+RING[1:-1]+[[0,0]],[RING[0]]*4]:
            with self.assertRaises(ValueError):
                tas.envelope(dict(type='Polygon',coordinates=[ring]))

    def test_geometry_cannot_cross_incidents_or_revisions(self):
        a = {k:v for k,v in row(1).items() if k not in ('bbox','parts','holes','vertices')}
        feature = dict(type='Feature',properties=dict(a),geometry=dict(type='Polygon',coordinates=[RING]))
        self.assertEqual(tas.pair(a,feature,'map.json')['FIRE_ID'],1)
        for k,v in [('FIRE_ID',9),('INCD_NO','updated'),('FIRE_NAME','new name'),
                    ('FIRE_TYPE','Planned Burn'),('REVISION',2026),('FIRE_AR_HA',201.)]:
            with self.assertRaises(ValueError):
                tas.pair(a,dict(feature,properties=dict(a,**{k:v})),'map.json')

    def test_resume_is_source_bound_and_offline(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            with patch.object(tas,'fetch',return_value=tas.encode({'features':[]})) as get:
                url = tas.PLAN['registry']
                stored = tas.request(folder,'registry',url,True)
                self.assertEqual(tas.request(folder,'registry',url,True),stored)
                self.assertEqual(tas.request(folder,'registry',url,False),stored)
                get.assert_called_once_with(url)
                with self.assertRaises(ValueError):
                    tas.request(folder,'registry',tas.PLAN['count'],True)
                path = folder/'registry.json'
                data = json.loads(path.read_bytes())
                data['payload'] = '{}'
                with self.assertRaises(ValueError):
                    tas.save(path,tas.encode(data))
                path.write_bytes(tas.encode(data))
                with self.assertRaises(ValueError):
                    tas.request(folder,'registry',url,False)

    @skipUnless(os.getenv('GA_FIRE_TAS_REGISTRY'),'requires frozen Tasmanian fire archive')
    def test_full_archive_without_network(self):
        with patch.object(tas,'fetch',side_effect=AssertionError('Offline only')):
            result = tas.verify(Path(os.environ['GA_FIRE_TAS_REGISTRY']))
        summary = result['summary']
        self.assertEqual(len(result['sources']),22)
        self.assertEqual((summary['total'],summary['distinct_nonempty_numbers']),(460,450))
        self.assertEqual((summary['candidate'],summary['isolated']),(436,418))
        self.assertEqual((summary['large'],summary['large_candidates'],summary['large_isolated']),(32,31,24))
        self.assertEqual((summary['parts'],summary['holes'],summary['vertices']),(679,546,833579))
        self.assertTrue(all(v['status']=='awaiting_confirmation' for v in result['records']))
        self.assertFalse(result['acceptance'] or result['training'] or result['field_evidence'])
        self.assertEqual(result['observations'],0)

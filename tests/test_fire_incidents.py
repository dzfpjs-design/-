"""Historical association tests. No requests or real incidents."""
from datetime import date
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scripts.fire_corpus import sha
from scripts.fire_incident_map import extract
from scripts.fire_incident_source import collect, FIELDS, query, validate, windows
from scripts.fire_incident_links import canonical, geometry, resolve
from scripts.fire_incident_score import first_response

VIEW = dict(group='archive', fire='20240801_GreenCreekFire', onset=1722470400,
            view='west-c', split='manifest')
CAMERA = dict(latitude=33., longitude=-116., azimuth_deg=359, horizontal_view_deg=90,
              match='published_view')
FIRE = dict(IrwinID='abc', IncidentName='Green Creek', IncidentTypeCategory='WF',
            POOState='US-CA', IsValid=1, UniqueFireIdentifier='C0001', CpxID=None,
            InitialLatitude=33.1, InitialLongitude=-116., FireDiscoveryDateTime=VIEW['onset']*1000)


def link(items, camera=CAMERA, views=None):
    return resolve(views or [VIEW], items, {'west-c':camera})


class IdentityTest(TestCase):
    def test_name_precision(self):
        self.assertEqual(canonical('GreenCreekFire'), canonical('GREEN CREEK'))
        self.assertNotEqual(canonical('Creek Fire'), canonical('Green Creek'))
        self.assertNotEqual(canonical('Border 3'), canonical('Border 31 Fire'))
        for name in ['FIRE','94Fire',None,'Unknown']:
            self.assertIsNone(canonical(name))

    def test_north_crossing_and_mapped_point(self):
        self.assertTrue(geometry(CAMERA,FIRE)['within'])
        self.assertEqual(link([FIRE])[0]['linked'],'abc')
        mapped = dict(FIRE, InitialLatitude=None,mapLatitude=33.11,mapLongitude=-116.)
        self.assertTrue(geometry(CAMERA,mapped)['within'])
        self.assertIsNone(link([dict(FIRE,mapLatitude=33.2,mapLongitude=-116.)])[0]['linked'])

    def test_partial_or_out_of_view_not_counted(self):
        for change in [dict(azimuth_deg=180),dict(azimuth_deg=None),
                       dict(match='same_camera_stem_unverified'),dict(latitude=31.5)]:
            self.assertIsNone(link([FIRE],dict(CAMERA,**change))[0]['linked'])
        for change in [dict(IncidentName='Creek'),dict(CpxID='complex'),dict(IsValid=0),
                       dict(FireDiscoveryDateTime=(VIEW['onset']+7201)*1000)]:
            self.assertIsNone(link([dict(FIRE,**change)])[0]['linked'])

    def test_same_name_repeated_id_and_shared_view(self):
        second = dict(FIRE,IrwinID='other')
        self.assertEqual(link([FIRE,second])[0]['status'],'multiple_names')
        self.assertIsNone(link([FIRE,dict(second,IncidentName='Other')])[0]['linked'])
        with self.assertRaises(ValueError):
            link([FIRE,FIRE])
        matches = link([FIRE],views=[VIEW,dict(VIEW,group='another')])
        self.assertEqual([r['status'] for r in matches],['shared_incident']*2)

    def test_bounds_and_partial_response(self):
        with self.assertRaises(ValueError):
            windows([dict(VIEW,onset=0)])
        spans = windows([VIEW,dict(VIEW,onset=VIEW['onset']+86400)])
        self.assertEqual(spans,[(date(2024,7,31),date(2024,8,4))])
        data = dict(spatialReference=dict(wkid=4326),
                    features=[dict(attributes={k:FIRE.get(k) for k in FIELDS.split(',')})])
        self.assertEqual(validate(data,spans)[0]['IncidentName'],'Green Creek')
        for change in [dict(spatialReference={}),dict(exceededTransferLimit=True),
                       dict(error={'code':400})]:
            with self.assertRaises(ValueError):
                validate(dict(data,**change),spans)

    def test_offline_split_replay_and_missing_batch(self):
        spans = [(date(2024,6,1),date(2024,6,3)),(date(2024,8,1),date(2024,8,4))]
        with TemporaryDirectory() as directory, patch('subprocess.run') as remote:
            root=Path(directory)
            for part in spans:
                with self.assertRaises(FileNotFoundError):
                    collect(root,spans,False)
                (root/(sha(query([part]).encode())+'.json')).write_text('{"features":[]}')
            self.assertEqual(collect(root,spans,False),[])
            remote.assert_not_called()

    def test_full_view_and_ignore_extra_fields(self):
        station = dict(lat=33,long=-116,cams={'west-c':dict(azimuth=0,horizontalView=90,extra=5)})
        text = 'const sites = '+json.dumps({'site':station})+'; throw "not code";'
        rows = extract(text,[VIEW,dict(VIEW,view='west')])['by_view']
        self.assertNotIn('extra',rows['west-c'])
        self.assertEqual(rows['west-c']['azimuth_deg'],0)
        self.assertEqual(rows['west']['match'],'unknown')

    def test_no_backdating_predictions(self):
        frames = [dict(t=t,truth=1,prediction=dict(score=1.)) for t in (-1,61,601)]
        self.assertIsNone(first_response(frames,'score',60))
        self.assertEqual(first_response(frames,'score',600),61)
        self.assertIsNone(first_response(frames[2:],'score',600))

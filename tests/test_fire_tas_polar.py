"""Development-only case and nuisance screens without loading an AHI band."""
from datetime import date, datetime, timedelta, timezone
from importlib.util import find_spec
import os
from pathlib import Path
from unittest import TestCase, skipUnless

if find_spec('shapely'):
    from shapely import STRtree
    from shapely.geometry import Point, box
    from scripts import fire_tas_polar as polar

UTC = timezone.utc
STAMP = datetime(2024,1,1,13,2,tzinfo=UTC)  # 2 January in Tasmania.
DATE = int(datetime(2024,1,2,tzinfo=UTC).timestamp()*1000)


def sample(start=STAMP,**kwargs):
    point = dict(lat=-41.,lon=146.,line=2,year=2024,frp=2.4,confidence='n',kind='0',
                 polar=start.isoformat(),daylight='N')
    point.update(kwargs)
    return start,point


@skipUnless(find_spec('shapely'),'requires the local geometry runtime')
class PolarTests(TestCase):
    def setUp(self):
        self.record = dict(IGN_DATE=DATE,INCD_START=DATE,INCD_END=DATE,FIRE_ID=31,OBJECTID=1,
                           INCD_NO='00000031',isolated=True,candidate=True,IGN_SEASON=20232024,
                           FIRE_NAME='Hills',FIRE_AR_HA=23.)
        self.area = box(145.99,-41.01,146.01,-40.99)
        self.rows = [(self.record,self.area)]

    def test_local_date_first_eligible_not_brightest(self):
        _,low = sample(confidence='l')
        early = [sample(STAMP,line=9,frp=85.),sample(),sample(STAMP+timedelta(minutes=5),line=10,frp=91.)]
        result = polar.choose(self.rows,early,{})
        case, = result['cases']
        self.assertEqual((case['id'],case['line'],case['frp'],case['season']),('00000031',2,2.4,202324))
        self.assertEqual(case['slot'],'2024-01-01T12:50:00+00:00')
        self.assertFalse(polar.choose(self.rows,[(STAMP,low)],{})['cases'])
        self.assertFalse(polar.choose(self.rows,[sample(STAMP-timedelta(minutes=3))],{})['cases'])
        self.assertFalse(polar.guarded(date(2023,1,2)))  # UTC archive starts at midday locally.

    def test_duplicate_ids_bad_geometry_nearby_conflict_or_no_time(self):
        distant = box(146.8,-41.01,146.81,-40.99)
        for more in [(dict(self.record,FIRE_ID=53),distant),
                     (dict(self.record,FIRE_ID=98,INCD_NO='12345678'),self.area),
                     (dict(self.record,INCD_NO='23333333',FIRE_ID=99,candidate=False),
                      box(146.055,-41.01,146.061,-40.99))]:
            self.assertFalse(polar.choose([*self.rows,more],[sample()],{})['cases'])
        self.assertFalse(polar.choose(self.rows,[sample(lon=self.area.bounds[0])],{})['cases'])
        for row in [dict(self.record,INCD_END=None),dict(self.record,isolated=False)]:
            self.assertFalse(polar.choose([(row,self.area)],[sample()],{})['cases'])

    def test_current_and_previous_exposure_never_replaced(self):
        slot = polar.nsw.slot_for(STAMP)
        shots = [sample(),sample(STAMP+timedelta(minutes=30),line=10)]
        for prior in (slot,slot-polar.STEP):
            panel = polar.choose(self.rows,shots,{prior:{'earlier'}})
            self.assertFalse(panel['cases'])
            self.assertEqual(panel['excluded'][0]['line'],2)
            self.assertEqual(panel['excluded'][0]['reasons'],['previous_archive'])
        self.assertEqual(polar.version(polar.HANDOVER[0]),'H08')
        self.assertEqual(polar.version(polar.HANDOVER[1]),'H09')

    def test_disjoint_supplement_never_reuses_baseline(self):
        alternative = [sample(),sample(STAMP+timedelta(minutes=16),confidence='l',lon=146.03)]
        self.assertFalse(polar.choose(self.rows,alternative,{})['cases'])
        empty = {'cases':[]}
        second = polar.choose(self.rows,alternative,{},empty)
        self.assertEqual(len(second['cases']),1)
        for delta in (-10,0,10):
            item = dict(second['cases'][0],id='00000032',
                        slot=(polar.nsw.slot_for(STAMP)+timedelta(minutes=delta)).isoformat())
            result = polar.choose(self.rows,alternative,{},dict(cases=[item]))
            self.assertIn('primary_slot',result['excluded'][0]['reasons'])
        item = dict(second['cases'][0],slot=(STAMP-timedelta(days=10)).isoformat())
        self.assertFalse(polar.choose(self.rows,alternative,{},dict(cases=[item]))['cases'])

    def test_other_returns_can_veto_even_in_supplement(self):
        for extra in [sample(STAMP+timedelta(minutes=15),lon=146.02,confidence='l'),
                      sample(STAMP-timedelta(minutes=1),kind='2')]:
            p = polar.choose(self.rows,[sample(),extra],{},{'cases':[]})
            self.assertFalse(p['cases'])
            self.assertEqual(p['counts']['excluded'],{'other_heat':1})

    def test_control_uses_same_row_excludes_perimeters_returns_and_groups(self):
        item, = polar.choose(self.rows,[sample()],{})['cases']
        x,y = item['pixel']
        def location(offset):
            return Point(*reversed(polar.nsw._coordinates(x+offset,y)))
        burned = location(6).buffer(.01)
        all_land = box(144.,-43.,148.,-40.)
        priority = {(item['slot'],x+9,y)}
        point = polar.control(item,STRtree([burned]),[(location(-6),'2')],all_land,priority)
        self.assertEqual(point['pixel'],[x-9,y])
        self.assertEqual(polar.nsw.segment_number(point['lat'],point['lon']),item['segment'])
        self.assertFalse(point['land_verified'])
        self.assertIsNone(polar.control(item,STRtree([all_land]),[],all_land,set()))

    @skipUnless(os.getenv('GA_TAS_POLAR_ROOT'),'requires frozen development sources')
    def test_rebuild_frozen_plans(self):
        base = Path(os.environ['GA_TAS_POLAR_ROOT'])
        root = base/'火场反查与同刻前序-0204'
        cases = []
        slots = set()
        for name,prior,size in [('塔州极轨',None,(7,7)),('塔州同次',root/'塔州极轨',(6,5))]:
            panel = polar.build(base,root/'塔州档案',prior)
            self.assertFalse(panel['training'] or panel['acceptance'] or panel['field_evidence'])
            self.assertEqual(polar.registry.encode(panel),(root/name/'plan.json').read_bytes())
            self.assertEqual((len(panel['cases']),panel['counts']['controls']),size)
            for r in panel['cases']:
                self.assertFalse(r['prior_scans'])
                stamp = datetime.fromisoformat(r['slot'])
                self.assertFalse(slots.intersection({stamp,stamp-polar.STEP}))
                slots.update((stamp,stamp-polar.STEP))
                if 'control' in r:
                    self.assertEqual(r['pixel'][1],r['control']['pixel'][1])
                cases.append(r)
        self.assertEqual(len({r['id'] for r in cases}),13)
        self.assertEqual(len(polar.nsw.first_pass({r['id']:[r] for r in cases})),13)

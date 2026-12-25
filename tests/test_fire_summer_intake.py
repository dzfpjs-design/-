"""Synthetic metadata only. No field devices or reviewer access."""
from collections import Counter
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scripts import fire_summer_intake as intake, fire_summer_registry as src, fire_summer_audit as audit
from scripts.fire_archive_clips import ZONE


def record(n=1):
    fields = dict.fromkeys(src.FIELDS.split(','))
    fields.update(OBJECTID=n,POOState='US-CA',IncidentTypeCategory='WF',
                  InitialLongitude=-117,InitialLatitude=33.05,IsValid=1,
                  UniqueFireIdentifier='US-001',IrwinID=f'00000000-0000-0000-0000-{n:012d}',
                  FireDiscoveryDateTime=1_780_000_000_000)
    return dict(attributes=fields,geometry=dict(x=-117,y=33.05))


class Selection(TestCase):
    def test_public_registry_changes_abort_before_lock(self):
        for wrong in (dict(OBJECTID=4),dict(POOState='US-OR'),dict(IncidentTypeCategory='RX'),
                      dict(FireDiscoveryDateTime=None)):
            item = record()
            item['attributes'].update(wrong)
            with self.assertRaises(ValueError):
                src.validate(dict(spatialReference=dict(wkid=4326),features=[item]),[1])
        with TemporaryDirectory() as tmp:
            path = Path(tmp)
            page = dict(spatialReference=dict(wkid=4326),features=[record()])
            with patch.object(src,'request',side_effect=[b'{"objectIds":[1]}',json.dumps(page).encode(),
                                                        b'{"objectIds":[1,2]}']):
                with self.assertRaisesRegex(ValueError,'Changed incident set'):
                    src.collect(path)
            self.assertFalse((path/'registry.json').exists())

    def test_unverified_and_ambiguous_numbers(self):
        x = record()['attributes']
        counts = Counter({'US-001':1})
        self.assertTrue(intake.eligible_identity(x,counts))
        for change in (dict(IsValid=0),dict(CpxID='parent'),dict(IsCpxChild=1),
                       dict(IsQuarantined=1),dict(InitialLongitude=0),dict(InitialLatitude=None)):
            self.assertFalse(intake.eligible_identity(dict(x,**change),counts))
        self.assertFalse(intake.eligible_identity(x,Counter({'US-001':2})))

    def test_separate_dates_and_unchanged_old_bounds(self):
        def when(month,day,hour=12):
            return int(datetime(2026,month,day,hour,0,10,tzinfo=ZONE).timestamp())
        for t in (when(7,22),when(9,22),when(12,21),when(12,22)):
            self.assertEqual(len(src.parts('A-n-mobo-c',t)),2)
            with self.assertRaises(ValueError):
                intake.old.parts('A-n-mobo-c',t)
        for t in (when(7,21),when(9,23),when(12,20),when(12,23),when(8,9,5),when(8,9,19)):
            with self.assertRaises(ValueError):
                src.parts('A-n-mobo-c',t)
        with self.assertRaises(ValueError):
            src.parts('../A-n-mobo-c',when(8,10))

    def test_rank_prefers_tree_cover_but_retains_sight_line_and_conflicts(self):
        row = dict(view=dict(height_m=2,km=10,margin=10,camera='fixed'),
                   initial_cover='10',mapped_cover='10',nearby=0,size=.1,gap_m=12,uid='1')
        other = dict(row,uid='2',initial_cover='50',mapped_cover='50',size=10)
        self.assertLess(intake.rank(row),intake.rank(other))
        for changed in (dict(nearby=1),dict(gap_m=800),dict(view=dict(row['view'],height_m=None)),
                        dict(view=dict(row['view'],height_m=210))):
            self.assertLess(intake.rank(other),intake.rank(dict(row,**changed)))

    def test_long_lived_fires_and_unplaced_locations(self):
        start = 1_800_000_000
        window = dict(epochs=[start,start+3600])
        row = dict(uid='selected',view=dict(lon=-117,lat=33,azimuth=0,hfov=70))
        def candidate(days,end=None,lat=33.05,mapped=33.05):
            item = record()
            item['attributes'].update(FireDiscoveryDateTime=(start-days*audit.DAY)*1000,
                                      FireOutDateTime=end,InitialLatitude=lat)
            item['geometry']['y'] = mapped
            return item
        rows = dict(selected=candidate(0),old=candidate(31),early=candidate(30),
                    closed=candidate(5,(start-1)*1000),swapped=candidate(5,1),
                    ongoing=candidate(2,start*1000),other=candidate(1,lat=32,mapped=32),
                    both_missing=candidate(4,lat=None,mapped=None),moved=candidate(3,lat=32),
                    later=candidate(-2))
        checks = audit.lookback(row,window,rows,{'early'})
        self.assertFalse(checks['eligible'])
        self.assertIsNone(checks['independent_fires'])
        self.assertEqual(checks['unplaced'],['both_missing'])
        matches = {v['uid']:v for v in checks['candidates']}
        self.assertEqual(set(matches),{'early','swapped','ongoing','moved'})
        self.assertTrue(matches['early']['prior'] and matches['swapped']['end_unknown'])
        self.assertFalse(matches['ongoing']['end_unknown'] or matches['moved']['initial'])
        self.assertTrue(matches['moved']['mapped'])

    def test_cross_day_ongoing_sources_link_their_windows_only_for_audit(self):
        start = 1_800_000_000
        view = dict(lon=-117,lat=33,azimuth=0,hfov=70)
        rows = {uid:dict(uid=uid,day=str(i),view=view) for i,uid in enumerate('abcd')}
        windows = [dict(uid=uid,epochs=[start+i*2*audit.DAY,start+i*2*audit.DAY+3540],
                        block='paired' if uid in 'bc' else uid) for i,uid in enumerate('abcd')]
        original = json.dumps(windows)

        def entry(offset,end=None,*,missing=False):
            item = record()
            item['attributes'].update(FireDiscoveryDateTime=(start+offset*audit.DAY)*1000,
                                      FireOutDateTime=None if end is None else end*1000)
            if missing:
                item['attributes']['InitialLatitude'] = None
                item['geometry'] = None
            return item
        second = windows[1]['epochs'][0]
        registry = {uid:entry(i*2,windows[i]['epochs'][-1]) for i,uid in enumerate('abcd')}
        registry.update(long=entry(-4,second),unknown=entry(-3,second,missing=True),
                        closed=entry(-6,start-1),old=entry(-35,second),
                        late=entry(9),other=entry(-2,second-1))
        baseline = audit.lookback(rows['a'],windows[0],registry,set())
        self.assertNotIn('old',{r['uid'] for r in baseline['candidates']})
        result = audit.dependencies(rows,windows,registry,{'unknown','long','other'})
        self.assertEqual(json.dumps(windows),original)
        self.assertEqual(result['exclusion_groups'],dict(a='0',b='0',c='0',d='3'))
        reasons = {(r['left'],r['right'],r['shared']) for r in result['links']}
        self.assertEqual(reasons,{('a','b','long'),('a','b','unknown'),('a','b','old'),
                                  ('b','c','paired')})
        self.assertEqual(result['contexts']['b']['prior'],['long','unknown'])
        self.assertEqual(result['contexts']['b']['unplaced'],['unknown'])
        self.assertFalse(result['acceptance'] or result['training'] or result['field_evidence'])
        self.assertIsNone(result['independent_fires'])
        self.assertEqual(result['accepted_events'],0)

    def test_denied_movie_is_not_retrieved_again(self):
        stem = '20260920_A-n-mobo-c_Q4'
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            data = b'1780000000.jpg\n'
            (folder/(stem+'.txt')).write_bytes(data)
            ref = dict(status='mp4_403',stem=stem,files=dict(txt=sha256(data).hexdigest()))
            (folder/(stem+'.json')).write_text(json.dumps(ref))
            with patch('subprocess.run',side_effect=AssertionError('network retry')):
                self.assertEqual(intake.old.fetch_part(folder,stem),ref)
                (folder/(stem+'.txt')).write_bytes(data+b' ')
                with self.assertRaises(ValueError):
                    intake.old.fetch_part(folder,stem)

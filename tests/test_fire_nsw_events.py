"""Synthetic fire registries, minute-stamped polar sightings and independent H09 decisions."""
from datetime import datetime, timedelta, timezone
from importlib.util import find_spec
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

if find_spec('shapely'):
    from shapely.geometry import Point, box
    from scripts import fire_nsw_archive as source, fire_nsw_events as events
    from scripts import fire_nsw_scans as scans, fire_nsw_compare as study

T = datetime(2024, 1, 1, 13, 2, tzinfo=timezone.utc)  # 00:02 on 2 January in Sydney
STAMP = T.isoformat()


def iso(seconds):
    return (T+timedelta(seconds=seconds)).isoformat()


def reading(delta=0, **kwargs):
    return dict(dict(observed_at=iso(delta), observed13_at=iso(delta), quality='usable', daylight='night',
                     bt07_k=312., bt13_k=295., delta_k=17., pixel=[3101, 4520], anomaly=False,
                     excess07_k=4., excess_delta_k=3., background_count=12), **kwargs)


@skipUnless(find_spec('shapely'), 'Requires Shapely for NSW boundary checks')
class PanelTests(TestCase):
    def setUp(self):
        day = int(T.timestamp()*1000)
        self.row = dict(FireYear=202324, FireNo='a', FireName='North', FireType=1, StartDate=day,
                        EndDate=day, AreaHa=600., OBJECTID=1)
        self.point = dict(lat=-35., lon=149., polar=STAMP, kind='0', confidence='n', line=1, frp=1)
        self.poly = box(148.96, -35.04, 149.04, -34.96)

    def candidates(self, *, more=(), known=(), point=None, row=None):
        records = [(row or self.row, self.poly, False), *more]
        return events.candidates(records, [(T, point or self.point)], known)

    def test_local_day_slot_and_isolation(self):
        self.assertEqual(events.dates(self.row)[0].isoformat(), '2024-01-02')
        old = T.replace(hour=12, minute=50)
        self.assertEqual(events.slot_for(T), old)
        self.assertEqual(events.slot_for(T.replace(minute=3)), T.replace(minute=0))
        self.assertFalse(self.candidates(known={old})[0])
        self.assertEqual(self.candidates(row=dict(self.row, FireType=2))[0]['A'][0]['role'], 'prescribed')
        for fields in (dict(kind='2'), dict(confidence='l'), dict(lon=148.96)):
            self.assertFalse(self.candidates(point=dict(self.point, **fields))[0])
        for fields in (dict(EndDate=None), dict(FireName='North Complex'), dict(FireNo=' ')):
            self.assertFalse(self.candidates(row=dict(self.row, **fields))[0])
        adjacent = dict(self.row, FireNo='B', OBJECTID=2, FireType=2, EndDate=None)
        self.assertFalse(self.candidates(more=[(adjacent, box(149.05,-35.1,149.1,-35), False)])[0])
        duplicate = dict(adjacent, FireNo=' A ')
        self.assertFalse(self.candidates(more=[(duplicate, box(150,-34,151,-33), False)])[0])

    def test_first_sighting_not_hottest_and_no_duplicate_event(self):
        first = self.candidates()[0]['A'][0]
        group = [dict(first, line=3, frp=99), dict(first, polar=iso(60), frp=120), first]
        x, y = first['pixel']
        later = dict(first, polar=iso(86400), id='B', name='South', pixel=[x+4, y-4])
        same = dict(later, id='C', name='NORTH', pixel=[x+20, y])
        other = dict(later, id='D', pixel=[x+15, y])
        selected = events.first_pass({'B':[later], 'C':[same], 'D':[other], 'A':group})
        self.assertEqual(selected, [first, other])

    def test_matched_background_excludes_nearby_firms_and_uses_same_row(self):
        groups, _, spots, tree = self.candidates()
        chosen = events.first_pass(groups)
        x, y = chosen[0]['pixel']
        lat, lon = events._coordinates(x+6, y)
        spots[T.astimezone(events.ZONE).date()+timedelta(days=1)].append(Point(lon, lat))
        events.controls(chosen, spots, tree)
        self.assertEqual(chosen[0]['control']['pixel'], [x-6, y])
        self.assertTrue(study.conservative_interior(chosen[0], self.poly))
        self.assertFalse(study.conservative_interior(chosen[0], box(148.999,-35.001,149.001,-34.999)))

    def test_exact_batches_missing_and_tampering(self):
        jobs = list(source.jobs(202324, list(range(1,43))))
        self.assertEqual([len(chunk) for _, _, chunk in jobs], [40,2])
        rows = [dict(slot=T.replace(minute=0).isoformat(), segment=8)]
        files = scans.requests(rows+rows)
        self.assertEqual(len(files), 4)
        self.assertTrue(all(url.endswith('/'+f) and '_S0810.' in f for f,url in files.items()))
        with TemporaryDirectory() as tmp, patch.object(scans, 'samples', return_value=rows):
            path = Path(tmp)/'development'
            path.mkdir()
            data = path/'scans.json'
            study.publish(data, dict.fromkeys(files))
            pin = study.digest(data.read_bytes())
            self.assertEqual(scans.checked_files(Path(tmp),'development',pin), dict.fromkeys(files))
            (path/next(iter(files))).write_bytes(b'new')
            with self.assertRaises(ValueError):
                scans.checked_files(Path(tmp),'development',pin)

    def test_two_clocks_and_no_future_or_cherry_picked_prior(self):
        for offset, valid in ((-300,True), (-300.001,False), (360,True), (360.001,False)):
            self.assertEqual(study.aligned(STAMP,reading(observed13_at=iso(offset))),valid)
        old = reading(-600, anomaly=True)
        self.assertEqual(study.preceding(old, reading(observed13_at=iso(.01)), STAMP)['which'],'previous')
        now = reading(quality='possibly_obscured', anomaly=None)
        self.assertFalse(study.preceding(old, now, STAMP)['eligible'])
        self.assertIsNone(study.preceding(reading(-661), reading(1), STAMP)['which'])

    def test_thresholds_and_unavailable_samples(self):
        for light, sw, diff in [('night',4,3),('day',6,5)]:
            row = reading(daylight=light, excess07_k=sw, excess_delta_k=diff)
            self.assertTrue(study.screen(row, {})['contrast'])
            for field in ('excess07_k', 'excess_delta_k'):
                self.assertFalse(study.screen({**row,field:row[field]-.001}, {})['contrast'])
        for overrides in (dict(quality='missing'), dict(daylight='twilight'), dict(delta_k=float('nan')),
                          dict(background_count=0), dict(quality='solar_interference')):
            self.assertEqual(study.screen(reading(**overrides), {}), dict.fromkeys(study.RULES,None))
        self.assertEqual(study.screen(reading(anomaly=True), {}), dict.fromkeys(study.RULES,True))
        for delta, ok in ((-539,False),(-540,True),(-660,True),(-661,False)):
            self.assertEqual(study.screen(reading(), reading(delta))['repeat'], ok)
        for old in (reading(-600, pixel=[3101,4521]), reading(-600, daylight='day'), {}):
            self.assertFalse(study.screen(reading(), old)['repeat'])
        answers = study.screen(reading(), reading(-600, excess07_k=1.5, excess_delta_k=.5))
        self.assertTrue(answers['rising'])
        self.assertFalse(answers['repeat'] or answers['primary'])

    def test_same_scan_counts_only_complete_wildfire_pairs(self):
        base = self.candidates()[0]['A'][0]
        rows, records = [], {}
        for i, role in enumerate(('wildfire','wildfire','prescribed')):
            x, y = base['pixel']
            target = dict(base, id=str(i), role=role, pixel=[x+i,y], control=dict(pixel=[x+10+i,y]))
            rows.append(target)
            for control, item in enumerate((target, target['control'])):
                key = study.digest(f"{base['slot']}/{item['pixel'][0]}/{y}".encode())
                current = reading(anomaly=not control)
                if i == 1 and control:
                    current = dict(quality='missing', observed_at=None, daylight=None)
                records[key] = dict(current=current, previous={}, decisions=study.screen(current, {}))
        with TemporaryDirectory() as tmp, patch.object(scans,'samples',return_value=rows), \
                patch.object(study,'geometry',return_value={1:self.poly}):
            root = Path(tmp)
            path = root/'development'
            path.mkdir()
            recipe = study.freeze(root)
            data = path/'predictions.json'
            study.publish(data, dict(recipe=recipe, part='development', files='pins', records=records))
            study.compare(root, 'development', recipe, 'pins', study.digest(data.read_bytes()))
            summary = json.loads((path/'comparison.json').read_bytes())['summary']
        self.assertEqual(summary['control']['all']['planned'],3)
        self.assertEqual(summary['control']['all']['eligible'],2)
        self.assertEqual(summary['control']['all']['missed']['primary'],2)
        self.assertEqual(summary['wildfire']['all']['eligible'],2)
        self.assertEqual(summary['prescribed']['all']['eligible'],1)
        for group in summary['same_scan'].values():
            self.assertEqual(group['eligible'],1)

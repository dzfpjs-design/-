"""Offline tests for a separate fixed-source audit. No archive or workspace needed."""
from datetime import UTC, datetime, timedelta
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless

from generic_agents.fire_thermal import ThermalSample

if find_spec('shapely'):
    from scripts import fire_fixed_site_audit as audit


EPOCH = datetime(2024,1,1,14,tzinfo=UTC)
CELL = (3000,4550)
POINT = (-37.7,149.6)


def frame(stamp=EPOCH, center=(320.,285.), *, cloud=False, water=False, sparse=False):
    grid = {} if sparse else {(x,y):(285.,282.) for x in range(2990,3011) for y in range(4540,4561)}
    grid[CELL] = center
    return ThermalSample('Himawari-9',CELL,stamp,stamp+timedelta(seconds=1),*POINT,1910.,grid,
                         cloud_masked=cloud,water_masked=water)


def record(pixel=CELL,minute=0,kind=2,conf='n'):
    return pixel,EPOCH+timedelta(minutes=minute),kind,conf,POINT


@skipUnless(find_spec('shapely'), 'Requires the NSW study environment')
class FixedSiteAudit(TestCase):
    def test_registry_counts_dates_not_detections_and_keeps_prior_mixed_flag(self):
        duplicate = record(minute=7)
        self.assertFalse(audit.sites([record(),duplicate]))
        # Cases along the segment edge are not eligible as full 21x21 windows.
        edge = (3000,4401)
        rows = [record(),duplicate,record(minute=1440),record(kind=0),
                record(edge),record(edge,1440)]
        self.assertEqual(audit.sites(rows),{CELL:dict(prior_days=2,prior_fire_days=1,location=POINT)})

    def test_nearby_fire_including_low_confidence_is_not_a_negative(self):
        registry = {CELL:dict(prior_days=3,prior_fire_days=0,location=POINT)}
        refs = audit.opportunities(registry,[record(),record(conf='l'),record((3001,4551),2,0,'l'),
                                             record((2998,4550),0,0),record((3001,4550),3,0)])
        self.assertEqual(len(refs),1)
        ref, = refs
        self.assertEqual((ref['type2'],ref['type2_nh'],ref['near_type0'],ref['near_type0_nh']),(2,1,1,0))
        unit, = audit.group(dict(records=refs),[dict(record=0,scan=0,clock=['a','b'],prior_clock=None)])[0]
        self.assertEqual(unit['risk'],'type2_near_fire')

    def test_duplicate_minutes_same_exposure_merge_all_conflicting_labels(self):
        registry = {CELL:dict(prior_days=4,prior_fire_days=0,location=POINT)}
        refs = audit.opportunities(registry,[record(),record(minute=1,kind=0)])
        matches = [dict(record=i,scan=0,clock=['a','b'],prior_clock=None) for i in range(2)]
        unit, = audit.group(dict(records=refs),matches)[0]
        self.assertEqual(unit['records'],[0,1])
        self.assertEqual(unit['risk'],'both')
        matches[1]['clock'] = ['a','c']
        with self.assertRaises(ValueError):
            audit.group(dict(records=refs),matches)

    def test_both_band_times_must_align_and_ties_choose_earlier(self):
        def pair(a,b):
            return [(EPOCH+timedelta(seconds=v)).isoformat() for v in (a,b)]
        stamp = EPOCH.isoformat()
        self.assertEqual(audit.choose(stamp,[(1,pair(330,331)),(2,pair(-271,-270))]),2)
        self.assertIsNone(audit.choose(stamp,[(1,pair(360,360.000001)),(2,pair(-300.1,-300))]))
        self.assertEqual(audit.choose(stamp,[(1,pair(-300,-300)),(2,pair(360,360))]),1)

    def test_overlap_retains_strong_cue_but_never_a_positive_or_clear_vote(self):
        night = audit.evaluate(frame(),POINT)
        self.assertTrue(night['raw']['anomaly'] and night['review'])
        self.assertEqual(night['quality'],'fixed_source')
        day = audit.evaluate(frame(EPOCH-timedelta(hours=12)),POINT)
        self.assertEqual(day['raw']['daylight'],'day')
        self.assertFalse(day['review'])
        for missing in [frame(sparse=True),frame(cloud=True),frame(water=True),frame(center=(285.,282.))]:
            self.assertFalse(audit.evaluate(missing,POINT)['review'])

    def test_pair_rejects_clock_drift_and_day_change(self):
        current = audit.evaluate(frame(),POINT)['raw']
        before = audit.evaluate(frame(EPOCH-timedelta(minutes=10)),POINT)['raw']
        self.assertTrue(audit.paired(current,before))
        self.assertFalse(audit.paired(current,dict(before,daylight='day')))
        self.assertFalse(audit.paired(current,dict(before,observed13_at=EPOCH.isoformat())))
        self.assertFalse(audit.paired(current,dict(before,pixel=[3001,4550])))
        self.assertFalse(audit.paired(current,{}))

    def test_modified_archive_is_rejected_before_decoding(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve()
            page = folder/'scan'
            page.write_bytes(b'expected')
            scan = dict(part='.',bands=[('scan',audit.digest(page.read_bytes()))])
            self.assertEqual(list(audit.blobs(folder,scan)),[b'expected'])
            page.write_bytes(b'changed')
            with self.assertRaises(ValueError):
                list(audit.blobs(folder,scan))

    def test_unusable_header_keeps_the_selected_exposure_unknown(self):
        from unittest.mock import patch
        flags = [(audit.hsd.SolarInterference,'solar_interference'),
                 (audit.hsd.HSDValidationError,'invalid')]
        for exc,quality in flags:
            with patch.object(audit.hsd,'thermal_sample',side_effect=exc('bad')) as read:
                result = audit.frame([b'b07',b'b13'],dict(slot=EPOCH.isoformat(),satellite='Himawari-9'),
                                     CELL,[EPOCH.isoformat()]*2,POINT)
                self.assertIsNone(result['review'])
                self.assertEqual(result['quality'],quality)
                self.assertFalse(audit.paired(result['raw'],{}))
                self.assertEqual(read.call_count,1)

    def test_wrong_frame_after_clock_selection_is_not_a_quality_exclusion(self):
        from unittest.mock import patch
        with patch.object(audit.hsd,'thermal_sample',return_value=frame()):
            with self.assertRaisesRegex(ValueError,'Changed target'):
                audit.frame([b'b07',b'b13'],dict(slot=EPOCH.isoformat(),satellite='Himawari-9'),
                            list(CELL),[EPOCH.isoformat()]*2,POINT)

    def test_repeated_hints_count_distinct_sites_and_keep_missing_unknown(self):
        row = dict(current=dict(raw=dict(daylight='day',background_count=32),quality='fixed_source',
                                review=False),risk='type2',pixel=list(CELL),prior_fire_days=0,
                   type2=True,type2_nh=True,near_type0=False,near_type0_nh=False,
                   primary=False,repeat=True,paired=True)
        missing = dict(row,current=dict(raw={},quality='invalid',review=None),
                       primary=None,repeat=None,paired=False)
        summary = audit.summarize([row,row,missing])
        self.assertEqual(summary['all']['repeat'],2)
        self.assertEqual(summary['all']['repeat_sites'],1)
        self.assertEqual(summary['all']['repeat_unknown'],1)
        self.assertEqual(summary['all']['review_unknown'],1)
        self.assertTrue(all(type(v) is int for group in summary.values() for v in group.values()))
        self.assertNotEqual(audit.seal([row]),audit.seal([dict(row,repeat=False)]))

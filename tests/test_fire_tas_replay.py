from datetime import datetime, timedelta, timezone
from importlib.util import find_spec
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless

READY = all(find_spec(x) for x in ('numpy','shapely','rasterio'))
if READY:
    from scripts import fire_tas_replay as study, fire_tas_surface as site, fire_tas_controls as controls
    from scripts.fire_occurrence_source import digest, publish, verified_json

STAMP = datetime(2025,2,3,4,tzinfo=timezone.utc)


def sample():
    x,y=study.fire_hsd._pixel(-42.4,147.09)
    return dict(role='wildfire',id='A',object_id=1,slot=STAMP.isoformat(),polar=STAMP.isoformat(),
                season=202425,lat=-42.4,lon=147.09,pixel=[x,y],segment=9)


@skipUnless(READY,'local satellite runtime required')
class SatellitePanels(TestCase):
    def test_spatial_and_clock_mismatch(self):
        point=sample()
        with self.assertRaises(ValueError):
            study.plan([point,point])
        with self.assertRaises(ValueError):
            study.plan([point | dict(control=point)])
        with self.assertRaises(ValueError):
            study.plan([point | dict(slot=(STAMP+timedelta(seconds=1)).isoformat())])
        with self.assertRaises(ValueError):
            study.plan([point | dict(pixel=[0,0])])
        points,files,_=study.plan([point])
        self.assertEqual(len(files),4)
        self.assertEqual(len(points),1)
        self.assertEqual(len(next(iter(points.values()))),2)

    def test_handover_uses_public_window_only(self):
        for t,number in [(study.backup.START-timedelta(minutes=10),9),(study.backup.START,8),
                         (study.backup.END,9)]:
            self.assertTrue(all(f'HS_H0{number}_' in key for key in study.sources(t,9)))

    def test_unknown_does_not_become_negative(self):
        prior=study.backup.unknown('missing','Unavailable')
        meta={'slot':STAMP.isoformat(),'polar':STAMP.isoformat()}
        raw=dict(key='test',current=prior,previous=prior,decisions=study.study.screen(prior,prior))
        row=study.outcome(meta,raw)
        self.assertFalse(row['eligible'] or row['paired'])
        self.assertTrue(all(row[k] is None for k in study.study.RULES))
        data=study.study.count([row])
        self.assertEqual(sum(data['missed'].values()),0)

    def test_missing_files_cannot_be_replaced_silently(self):
        with TemporaryDirectory() as td:
            path=Path(td)
            publish(path/'scans.json',{'a':None})
            pin=digest((path/'scans.json').read_bytes())
            study.checked(path,{'a':'u'},pin)
            (path/'a').write_bytes(b'other')
            with self.assertRaises(ValueError):
                study.checked(path,{'a':'u'},pin)

    def test_both_bands_must_match(self):
        for delta,expected in [(-301,False),(-300,True),(360,True),(361,False)]:
            row=dict(observed_at=STAMP.isoformat(),observed13_at=(STAMP+timedelta(seconds=delta)).isoformat())
            self.assertEqual(study.study.aligned(STAMP.isoformat(),row),expected)

    def test_no_future_heat_or_unknown_land(self):
        day=STAMP.date()
        prior={1:{day+timedelta(days=i) for i in (-366,-365,-1,0,2)}}
        self.assertEqual(site.days_before(prior,STAMP)[1],2)
        self.assertEqual(site.days_before(prior,STAMP.replace(hour=0))[1],2)
        for args,expected in [((100,100,0,0),True),((100,99,0,0),False),
                              ((100,100,1,0),False),((100,100,0,1),False)]:
            self.assertEqual(controls.supports_land(site.surface.status(*args)),expected)

    @skipUnless(os.getenv('GA_TAS_POLAR_ROOT'),'requires the pinned HSD and cloud observations')
    def test_source_replay_without_network(self):
        base=Path(os.environ['GA_TAS_POLAR_ROOT'])/'火场反查与同刻前序-0204'
        folders=[base/'塔州极轨',base/'塔州同次']
        for folder,cohort,proof in zip(folders,controls.COHORTS,site.cloud.RESULTS,strict=True):
            comparison=verified_json(folder/'comparison.json',proof)
            keys,urls,labels,protocol=study.freeze(folder,cohort)
            frozen=verified_json(folder/'predictions.json',comparison['predictions'])
            self.assertEqual(protocol,frozen['protocol'])
            pins=study.checked(folder/'scans',urls,frozen['manifest'])
            self.assertEqual(len(keys),len(comparison['rows']))
            for row in comparison['rows']:
                key=row['key']
                original=study.sample((folder/'scans',key,keys[key],pins))
                self.assertEqual(original,frozen['rows'][key])
                self.assertEqual(study.outcome(labels[key],original),row)
            self.assertEqual(comparison['summary'],study.summarize(comparison['rows']))
            self.assertFalse(comparison['acceptance'] or comparison['field_evidence'])
        site.cloud.run(folders,base/'塔州云图')
        surface=verified_json(base/'历史地表/verification.json','52343ea87c92c043bb3f09aa304504b19baaf6e6e6a2c225806a22fd35839fbc')
        self.assertEqual(len(surface['records']),25)
        ref=verified_json(base/'陆地对照/controls.json','dd86b582afb46100562f8d2e37bf2a037a7a7e405e38b4e240a51ed4d835a8c1')
        controls.score(folders,base/'陆地对照',ref['selection'])
        self.assertFalse(ref['acceptance'] or ref['field_evidence'])

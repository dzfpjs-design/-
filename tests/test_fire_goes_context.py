"""Pure synthetic satellite tests. Public 2025 GOES replay is explicitly opt-in."""
from datetime import datetime,timedelta
from hashlib import md5
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase,skipUnless
from unittest.mock import patch

from scripts import fire_goes_context as ctx
from scripts.fire_joint_overpass import classify as legacy


E = dict(id='case1',lon=-118.5,lat=34.1,at='2025-01-07T18:05:10Z')
HOUR = datetime(2025,1,7,18,tzinfo=ctx.UTC)
RAW = b'\x89HDF\r\n\x1a\n'+b'example'
TAG = md5(RAW,usedforsecurity=False).hexdigest()


def listing(*minutes):
    prefix = ctx.prefix(HOUR)
    items = []
    for m in minutes:
        name = f'OR_ABI-L2-FDCC-M6_G18_s202500718{m:02}171_e202500718{m+2:02}545_c202500718{m+3:02}135.nc'
        items.append(f'<Contents><Key>{prefix}{name}</Key><ETag>"{TAG}"</ETag>'
                     f'<Size>{len(RAW)}</Size></Contents>')
    return (f'<ListBucketResult><Name>noaa-goes18</Name><Prefix>{prefix}</Prefix>'
            f'<KeyCount>{len(items)}</KeyCount><IsTruncated>false</IsTruncated>'
            +''.join(items)+'</ListBucketResult>').encode()


def scan(m,kind='heat',*,filtered=False,neighbor=False):
    at = HOUR + timedelta(minutes=m)
    return dict(slot=ctx.utc(at),start=ctx.utc(at+timedelta(seconds=17)),
                end=ctx.utc(at+timedelta(minutes=2)),created=ctx.utc(at+timedelta(minutes=3)),
                center=dict(state=kind,filtered=filtered),center_lonlat=[-118.5,34.1],
                neighbors=[dict(state='heat' if neighbor else 'quiet')])


class Context(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.target = Path(tmp.name).resolve()/'review-by-custodian'
        self.event, = ctx.events([E])

    def test_geometry_selected_before_satellite_data(self):
        a = dict(IncidentTypeCategory='WF',FireDiscoveryDateTime=1736274600123,IrwinID='one',
                 InitialLongitude=-118,InitialLatitude=34)
        feature = dict(attributes=a,geometry=dict(x=-118.5,y=34.1))
        data = dict(spatialReference=dict(wkid=4326),features=[feature])
        row, = ctx.events(data)
        self.assertEqual(row['location'],'registry_map')
        self.assertEqual(row['point'],[-118.5,34.1])
        self.assertEqual(row['at'],'2025-01-07T18:30:00.123000Z')
        feature['geometry'] = None
        self.assertEqual(ctx.events(data)[0]['location'],'registry_initial')
        for changed in [dict(spatialReference=dict(wkid=3857)),dict(exceededTransferLimit=True)]:
            with self.assertRaises(ValueError):
                ctx.events(dict(data,**changed))

    def test_reject_ambiguous_input(self):
        for data in ([dict(E,at='2025-01-07T18:30')], [dict(E,lat=True)], [dict(E,lon=float('nan'))],
                     [E,dict(E,id='CASE1')],[dict(E,source='https://invalid.example')]):
            with self.assertRaises(ValueError):
                ctx.events(data)

    def test_slots_cross_year_and_local_offset(self):
        event, = ctx.events([dict(E,at='2025-01-01T08:00:51+08:00')])
        a,b = ctx.slots(event,5,5)
        self.assertEqual((ctx.utc(a),ctx.utc(b)),('2024-12-31T23:56:00Z','2025-01-01T00:01:00Z'))
        self.assertEqual(ctx.prefix(a),'ABI-L2-FDCC/2024/366/23/')
        for pair in [(5,6), (0,0), (5,-5), (1000,5)]:
            with self.assertRaises(ValueError):
                ctx.slots(event,*pair)

    def test_listing_does_not_hide_missing_or_duplicate_scans(self):
        self.assertEqual(ctx.catalogue(listing(),HOUR),{})
        self.assertEqual(len(ctx.catalogue(listing(1,11),HOUR)),2)
        raw = listing(1)
        for corrupt in (listing(1,1),listing(2),raw.replace(b'false',b'true'),raw.replace(b'G18',b'G19'),
                        raw.replace(b'goes18',b'goes16'),raw.replace(b'2025/',b'2026/'),
                        raw.replace(b'OR_',b'../OR_'),raw.replace(b'20250071804135',b'20250071800135')):
            with self.assertRaises(ValueError):
                ctx.catalogue(corrupt,HOUR)

    def test_cloud_and_quality_are_never_quiet(self):
        for mask,quality,expected in [(12,0,'cloud_contaminated'),(32,0,'cloud_contaminated'),
                                      (100,2,'opaque_cloud'),(100,1,'quiet'),(10,4,'gap'),
                                      (100,3,'gap'),(30,0,'heat'),(14,0,'uncertain')]:
            row = dict(flag=mask,quality=quality,kind=legacy(mask,quality))
            self.assertEqual(ctx.classify(row),expected)

    def test_no_future_or_adjacent_heat_in_current_assessment(self):
        scans = [scan(1,'opaque_cloud',neighbor=True),scan(6),scan(11,filtered=True),
                 scan(16),scan(21),dict(slot=ctx.utc(HOUR+timedelta(minutes=26)),gap='missing'),scan(31)]
        report = ctx.summarize(self.event,scans)
        self.assertEqual(report['last_created_by_registration']['state'],'opaque_cloud')
        self.assertEqual(report['neighbor_heat_only'],[scans[0]['slot']])
        self.assertEqual(report['first_center_heat_product']['creation_minus_registration_s'],230)
        self.assertEqual(report['consecutive_unfiltered_center_heat'],[[scans[3]['slot'],scans[4]['slot']]])
        self.assertEqual(report['counts']['missing'],1)
        self.assertEqual(report['unfiltered_center_heat_count'],4)
        self.assertEqual(report['missing_slots'],[scans[5]['slot']])
        late = dict(self.event,at='2025-01-07T18:27:59Z')
        latest = ctx.summarize(late,scans)['last_created_by_registration']
        self.assertEqual(latest['slot'],scans[4]['slot'])
        self.assertEqual(ctx.summarize(late,[*scans[:5],scan(26,'quiet'),scans[-1]])
                         ['last_created_by_registration'],latest)
        self.assertIsNone(ctx.summarize(late,scans,version=1)['last_created_by_registration'])
        stale = dict(late,at='2025-01-07T18:34:01Z')
        self.assertIsNone(ctx.summarize(stale,scans[:-1])['last_created_by_registration'])

    def test_filtered_heat_is_distinct_from_first_unfiltered_product(self):
        scans = [scan(1,filtered=True),scan(6,'uncertain'),scan(11,filtered=True)]
        report = ctx.summarize(self.event,scans)
        self.assertTrue(report['first_center_heat_product']['filtered'])
        self.assertTrue(report['last_created_by_registration']['filtered'])
        self.assertEqual(report['unfiltered_center_heat_count'],0)
        self.assertIsNone(report['first_unfiltered_center_heat_product'])
        self.assertEqual(report['consecutive_unfiltered_center_heat'],[])
        mixed = ctx.summarize(self.event,[*scans,scan(16),scan(21,filtered=True)])
        self.assertEqual(mixed['unfiltered_center_heat_count'],1)
        self.assertFalse(mixed['first_unfiltered_center_heat_product']['filtered'])
        self.assertEqual(mixed['first_unfiltered_center_heat_product']['slot'],scan(16)['slot'])
        self.assertEqual(mixed['consecutive_unfiltered_center_heat'],[])
        self.assertEqual(mixed['last_created_by_registration'],report['last_created_by_registration'])

    def test_offline_verification_of_sealed_v1_does_not_upgrade_receipts(self):
        # Build a synthetic v1 fixture in this test's temporary directory.
        observed = {k:v for k,v in scan(1,filtered=True).items() if k!='slot'}
        with patch.object(ctx,'observe',return_value=observed):
            with patch.object(ctx,'download',side_effect=[listing(1),RAW]):
                ctx.run(self.target,[E],5,5,fetch=True)
            request,report = self.target/'request.json',self.target/'context.json'
            plan,body = json.loads(request.read_bytes()),json.loads(report.read_bytes())
            self.assertEqual(plan['version'],2)
            plan['version'] = 1
            body['request'] = ctx.digest(plan)
            row, = body['events']
            for key in ('unfiltered_center_heat_count','first_unfiltered_center_heat_product','missing_slots'):
                del row[key]
            for key in ('first_center_heat_product','last_created_by_registration'):
                del row[key]['filtered']
            request.write_bytes(ctx.encode(plan))
            report.write_bytes(ctx.encode(body))
            pin = ctx.digest(body)
            with patch.object(ctx,'download',side_effect=AssertionError('Verify must be offline')):
                self.assertEqual(ctx.run(self.target,[E],5,5,verify=pin),pin)
            self.assertEqual(request.read_bytes(),ctx.encode(plan))
            self.assertEqual(report.read_bytes(),ctx.encode(body))

    def test_unavailable_product_is_not_a_quiet_observation(self):
        with patch.object(ctx,'download',return_value=listing()) as fetch:
            pin = ctx.run(self.target,[E],5,5,fetch=True)
            self.assertEqual(fetch.call_count,1)
        source = self.target/'context.json'
        report = json.loads(source.read_bytes())
        self.assertEqual(report['events'][0]['counts'],{'missing':2})
        self.assertFalse(any(report[k] for k in ctx.PRIVATE if k!='audience'))
        self.assertEqual(source.stat().st_mode & 0o077,0)
        self.assertEqual(self.target.stat().st_mode & 0o077,0)
        with patch.object(ctx,'download',side_effect=AssertionError('Verify must be offline')):
            self.assertEqual(ctx.run(self.target,[E],5,5,verify=pin),pin)
            with self.assertRaises(ValueError):
                ctx.run(self.target,[dict(E,lat=33.0)],5,5,verify=pin)
            with self.assertRaises(ValueError):
                ctx.run(self.target,[E],5,5,verify='0'*64)
            source.write_bytes(source.read_bytes()+b' ')
            with self.assertRaises(ValueError):
                ctx.run(self.target,[E],5,5,verify=pin)

    def test_resume_after_partial_download_recheck_every_byte_and_reuse_scans(self):
        rows = [E,dict(E,id='case2',lat=34.25)]
        with patch.object(ctx,'download',side_effect=[listing(1,6),RAW,b'incomplete']):
            with self.assertRaises(ValueError):
                ctx.run(self.target,rows,5,5,fetch=True)
        self.assertFalse((self.target/'context.json').exists())
        self.assertEqual(len(list(self.target.glob('*.nc'))),1)
        def observe(path,point):
            at = ctx.product_times(path.name)[0]
            return {k:v for k,v in scan(at.minute).items() if k!='slot'}
        with patch.object(ctx,'observe',side_effect=observe):
            with patch.object(ctx,'download',return_value=RAW) as fetch:
                pin = ctx.run(self.target,rows,5,5,fetch=True)
                self.assertEqual(fetch.call_count,1)
            self.assertEqual(len(list(self.target.glob('*.nc'))),2)
            with patch.object(ctx,'download',side_effect=AssertionError('Cannot fetch again')):
                self.assertEqual(ctx.run(self.target,rows,5,5,verify=pin),pin)
                path = next(self.target.glob('*.nc'))
                path.write_bytes(RAW[:-1]+b'x')
                with self.assertRaises(ValueError):
                    ctx.run(self.target,rows,5,5,fetch=True)

    def test_block_nonprivate_or_reviewer_output_and_links(self):
        self.target.mkdir(mode=0o700)
        self.target.chmod(0o755)
        with patch.object(ctx,'download',side_effect=AssertionError('Do not fetch')):
            with self.assertRaises(ValueError):
                ctx.run(self.target,[E],5,5,fetch=True)
            self.target.chmod(0o700)
            (self.target/'review.sqlite').touch()
            with self.assertRaises(ValueError):
                ctx.run(self.target/'nested',[E],5,5,fetch=True)
            link = self.target.parent/'aliased'
            link.symlink_to(self.target,target_is_directory=True)
            with self.assertRaises(ValueError):
                ctx.run(link,[E],5,5,fetch=True)

    @skipUnless(os.getenv('GA_GOES_PUBLIC_ARCHIVE'),'Optional public two-fire archive')
    def test_public_january_2025_reproduces_independent_published_clock_check(self):
        data = [dict(id='Palisades',lon=-118.55112333982903,lat=34.06778264028937,at='2025-01-07T18:30:00Z'),
                dict(id='Eaton',lon=-118.10545217541261,lat=34.19163487926563,at='2025-01-08T02:18:47Z')]
        source = Path(os.environ['GA_GOES_PUBLIC_ARCHIVE'])
        with patch.object(ctx,'download',side_effect=AssertionError('No network')):
            receipt = ctx.run(self.target,data,30,30,archive=source)
            self.assertEqual(receipt,ctx.run(self.target,data,30,30,verify=receipt))
        output = json.loads((self.target/'context.json').read_bytes())
        self.assertEqual(len(list(self.target.glob('*.nc'))),24)
        for row in output['events']:
            self.assertEqual(len(row['scans']),12)
            self.assertEqual(row['last_created_by_registration']['state'],'quiet')
            self.assertEqual(row['first_center_heat_product']['creation_minus_registration_s'],
                             {'Palisades':252.5,'Eaton':925.3}[row['id']])

"""Cloud evidence is observation context, not a veto on wildfire or a new label."""
from datetime import datetime, timedelta, timezone
from os import getenv
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from scripts import fire_nsw_conditions as conditions
from scripts import fire_nsw_mask as mask
from scripts import fire_nsw_mask_source as source

KEY='9202412141410'
SLOT=datetime(2024,12,14,14,10,tzinfo=timezone.utc)
NAME='AHI-CMSK_v1r1_h09_s202412141410206_e202412141419400_c202412141427579.nc'
BASE,PREFIX,_=source.target(KEY)
INDEX=f"""<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">
<Name>noaa-himawari9</Name><Prefix>{PREFIX}</Prefix><IsTruncated>false</IsTruncated>
<Contents><Key>{PREFIX+NAME}</Key><ETag>&quot;{'0'*32}-3&quot;</ETag>
<Size>4000000</Size></Contents></ListBucketResult>""".encode()


class NativeCloud(TestCase):
    def test_satellite_date_and_prefix_cannot_be_substituted(self):
        self.assertEqual(source.parse(KEY,INDEX)['url'],BASE+PREFIX+NAME)
        for original,replacement in [(b'h09',b'h08'),(b'false',b'true'),(b'noaa-himawari9',b'noaa-himawari8'),
                                      (b'_s202412141410',b'_s202412141420'),(b'4000000',b'990000000')]:
            with self.assertRaises(ValueError):
                source.parse(KEY,INDEX.replace(original,replacement))
        dup=INDEX[INDEX.index(b'<Contents>'):INDEX.index(b'</ListBucketResult>')]
        with self.assertRaises(ValueError):
            source.parse(KEY,INDEX.replace(b'</ListBucketResult>',dup+b'</ListBucketResult>'))

    def test_different_precision_only_allows_common_interval(self):
        item=source.parse(KEY,INDEX)
        a,b=SLOT+timedelta(seconds=20),SLOT+timedelta(seconds=579)
        first,last=mask.coverage(item,a,b)
        self.assertEqual(first,a+timedelta(seconds=.6))
        self.assertEqual(last,b)
        for one,two in [(a,b-timedelta(seconds=1)),(a+timedelta(seconds=1),b),(a-timedelta(seconds=1),b)]:
            with self.assertRaises(ValueError):
                mask.coverage(item,one,two)
        row=dict(slot=SLOT.isoformat(),satellite=9,latitude=-32.,longitude=145.,
                 observed_at=(a+timedelta(seconds=500)).isoformat(),b13_at=b.isoformat())
        created=datetime.fromisoformat(item['created'])
        fields=(-32.,145.,3,2,.93)
        result=mask.classify(row,fields,first,last,created)
        self.assertEqual((result['mask'],result['lag_s']),('cloudy',558))
        for update in [dict(observed_at=a.isoformat()),dict(b13_at=(b+timedelta(milliseconds=1)).isoformat()),
                       dict(latitude=-32.01),dict(longitude=145.01)]:
            with self.assertRaises(ValueError):
                mask.classify(row | update,fields,first,last,created)
        for invalid in [(4,2,.99),(0,-128,.1),(1,1,-999.),(2,4,float('nan'))]:
            with self.assertRaises(ValueError):
                mask.classify(row,fields[:2]+invalid,first,last,created)

    def test_cloud_status_cannot_cancel_an_existing_signal_or_fill_missing_scans(self):
        r=dict(eligible=True,primary=True,repeat=True,cmsk='cloudy',light='night',interior=False,
               tag='wildfire',event='A',satellite=8,slot=SLOT.isoformat(),
               current=dict(excess07_k=1.8,excess_delta_k=0.6,pixel=[1,2]))
        missed=r | dict(primary=False,repeat=False,cmsk='clear')
        ref=missed | dict(tag='control',current=dict(excess07_k=1.5,excess_delta_k=0.2,pixel=[2,1]))
        report=conditions.summarize([r,missed,dict(eligible=False)])
        self.assertEqual((report['repeat'],report['unavailable'],report['clear_weak']),(1,1,1))
        self.assertEqual(report['detected'],{'cloudy':1})
        self.assertIsNone(conditions.cross_check(r,ref))
        self.assertEqual(conditions.cross_check(missed,ref)['excess_over_control_k'],.4)
        for changes in (dict(slot='other'),dict(event='other'),dict(satellite=9),dict(current=missed['current'])):
            with self.assertRaises(ValueError):
                conditions.cross_check(missed,ref | changes)
        self.assertIsNone(conditions.relation([])['median_k'])

    def test_offline_missing_duplicate_and_damaged_pages(self):
        item=source.parse(KEY,INDEX)
        with TemporaryDirectory() as tmp, patch.object(mask,'read_bytes') as request:
            path=Path(tmp)
            with self.assertRaises(ValueError):
                mask.Product(path,item,False)._block(0)
            request.assert_not_called()
            request.return_value=b'a'*mask.BLOCK
            original=mask.Product(path,item,True)._block(0)
            self.assertEqual(mask.Product(path,item,False)._block(0),original)
            one,=path.glob('*.bin')
            one.write_bytes(b'b'*mask.BLOCK)
            with self.assertRaises(ValueError):
                mask.Product(path,item,False)._block(0)
            (path/'0-invalid.bin').write_bytes(original)
            with self.assertRaises(ValueError):
                mask.Product(path,item,True)._block(0)
            request.assert_called_once()

    @skipUnless(getenv('GA_NSW_MASK') and getenv('GA_NSW_HSD'),'Local NOAA archive required')
    def test_matching_sources_including_handover_and_offline_restart(self):
        root,path=map(Path,[getenv('GA_NSW_HSD'),getenv('GA_NSW_MASK')])
        observed=conditions.evaluate(root,path)
        self.assertEqual(observed['by_tag']['wildfire']['detected']['cloudy'],2)
        self.assertEqual(observed['by_tag']['wildfire']['clear_missed'],61)
        self.assertEqual(observed['by_tag']['wildfire']['clear_weak'],56)
        self.assertEqual(observed['paired_clear_missed']['wildfire']['all']['higher'],35)
        self.assertFalse(observed['acceptance'] or observed['field_evidence'])
        frozen=mask.verified_json(path/'inventory.json',mask.INDEX)
        selection=source.selection(root)
        self.assertEqual(len(selection),129)
        self.assertEqual(sum(len(v) for k,v in selection.items() if k.startswith('8')),31)
        with patch.object(source,'urlopen',side_effect=AssertionError('Unexpected request')):
            for key in [KEY,min(selection),min(k for k in selection if k.startswith('9'))]:
                self.assertEqual(mask.extract((path,key,frozen['entries'][key],selection[key],False))[1].keys(),
                                 selection[key].keys())

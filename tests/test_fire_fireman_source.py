"""No network calls. Public archive replay requires the private, opened FireMan cache."""
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase,skipUnless
from unittest.mock import MagicMock,patch
import xml.etree.ElementTree as ET
from zipfile import ZipFile

from scripts import fire_fireman_source as public


def sequence():
    root = ET.Element('annotations')
    for i in range(64):
        item = ET.SubElement(root,'image',id=str(i),name=f'frame_{i:06d}')
        for key,first in [('fire',35),('smoke',16)]:
            tag = ET.SubElement(item,'tag',label=key)
            ET.SubElement(tag,'attribute',name=key+'_presence').text = 'yes' if i>=first else 'no'
        if i>=26:
            ET.SubElement(item,'box',label='smoke_region')
    return root


class Windows(TestCase):
    def test_frame_tag_is_not_a_box(self):
        _,smoke,_,boxes,ok,profile = public.onset(sequence())
        self.assertTrue(ok and smoke[16] and not boxes[16])
        self.assertEqual(profile,dict(first_smoke=16,first_box=26,first_fire=35))

    def test_uncertain_or_earlier_positive_cannot_be_a_clean_lead_in(self):
        for kind in ('smoke','fire'):
            for value in ('yes',None):
                root = sequence()
                root[5].find(f"tag[@label='{kind}']/attribute").text = value
                self.assertFalse(public.onset(root)[4])
        root = sequence()
        extra = ET.SubElement(root[4],'tag',label='smoke')
        ET.SubElement(extra,'attribute',name='smoke_presence').text = 'yes'
        self.assertFalse(public.onset(root)[4])

    def test_missing_frame_is_not_interpolated(self):
        root = sequence()
        root.remove(root[10])
        with self.assertRaises(ValueError):
            public.onset(root)

    def test_no_unrelated_members_in_merged_requests(self):
        frames = [SimpleNamespace(header_offset=n) for n in (15,1,4)]
        self.assertEqual(public.batches(frames,{1:4,4:8,8:15,15:30}),[(1,8),(15,30)])

    def test_wrong_crc_or_name_not_extracted(self):
        output = io.BytesIO()
        with ZipFile(output,'w') as archive:
            archive.writestr('demo.txt',b'abc')
            info = archive.infolist()[0]
            raw = output.getvalue()[:archive.start_dir]
        self.assertEqual(public.member(info,raw),b'abc')
        for data in (raw[:-1]+b'd',raw.replace(b'demo',b'temp')):
            with self.assertRaises(ValueError):
                public.member(info,data)

    def test_wrong_http_status_or_range_stops_before_body(self):
        for status,content_range in [(200,None),(403,None),(206,'bytes 0-3/8')]:
            opener = MagicMock()
            response = opener.open.return_value.__enter__.return_value
            response.status = status
            response.getheader.return_value = content_range
            with patch.object(public,'build_opener',return_value=opener):
                with self.assertRaises(ValueError):
                    public.request(0,4)
                response.read.assert_not_called()

    def test_reserve_once_and_stop_on_refusal(self):
        with TemporaryDirectory() as tmp,patch.object(public,'request',side_effect=OSError()) as read:
            root = Path(tmp).resolve()
            cache = public.Cache(root,True)
            with self.assertRaises(OSError):
                cache.part(0,4)
            with self.assertRaises(ValueError):
                public.Cache(root,True).part(10,14)
            read.assert_called_once_with(0,4)

    def test_conflicting_storage_or_oversize_never_fetches(self):
        with TemporaryDirectory() as tmp,patch.object(public,'request') as read:
            root = Path(tmp).resolve()
            with self.assertRaises(ValueError):
                public.Cache(root,True).part(0,public.LIMIT+1)
            with self.assertRaises(ValueError):
                public.Cache(root,False).part(0,4)
            (root/'review.sqlite').touch()
            with self.assertRaises(ValueError):
                public.Cache(root,True)
            read.assert_not_called()

    @skipUnless(os.getenv('GA_FIREMAN_ROOT'),'Needs previously obtained RGB labels and samples')
    def test_real_archive_reproducible_offline(self):
        root = Path(os.environ['GA_FIREMAN_ROOT'])
        with patch.object(public,'request',side_effect=AssertionError('Unexpected network')):
            digest = public.run(root)
        self.assertEqual(digest,'32ef57e12a16d6dbc4f36bf5dd5b78cfe9f667f51f43598e9d7673c0888b80a6')
        images = json.loads((root/'frames.json').read_bytes())
        self.assertFalse(images['acceptance'] or images['training'] or images['field_evidence'])
        self.assertIsNone(images['independent_fires'])
        self.assertEqual(images['clock'],'frame_index_only')
        self.assertEqual(sum(r['smoke'] for r in images['rows']),96)
        self.assertEqual(sum(bool(r['boxes']) for r in images['rows']),77)
        for name,start,box,fire in [('train_013',188,207,220),('val_003',176,176,201)]:
            window = [r for r in images['rows'] if r['stream']==name]
            self.assertEqual([r['frame'] for r in window],list(range(start-16,start+48)))
            self.assertTrue(all(r['smoke']==(r['frame']>=start) and bool(r['boxes'])==(r['frame']>=box)
                                and r['fire']==(r['frame']>=fire) for r in window))
            self.assertTrue(all(public.pin((root/r['file']).read_bytes())==r['sha256'] for r in window))

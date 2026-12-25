"""Cohort and recovery rules exercised without labels or private images."""
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from zlib import crc32

from scripts import fire_projectx_followup as fetch
from scripts import fire_projectx_followup_clock as clocks
from scripts import fire_projectx_followup_views as views
from scripts import fire_projectx_review as review
from scripts.fire_blind_infer import encode


def registration():
    return dict(pair=dict(days=0, minute_delta=0, same_name=True, distance_m=800, complex=False,
                          county_match=True,source="ST-NASF"),
                flags=[],local="2018-06-19T13:42:44-07:00")


SPAN = dict(first="2018-06-19T13:42:14.050",last="2018-06-19T13:43:14.050",start=102,end=132)


class Followup(TestCase):
    def test_registration_only_selects_continuous_minute_never_an_onset(self):
        before = dict(SPAN,last="2018-06-19T13:43:14.040")
        after = dict(SPAN,first="2018-06-19T13:43:14.050",last="2018-06-19T13:44:14.050")
        self.assertEqual(views.eligible(registration(),[before,SPAN,after]),[[102,132]])
        self.assertEqual(views.eligible(dict(registration(),flags=["neighbors"]),[SPAN]),[])
        self.assertEqual(views.eligible(dict(registration(),pair=None),[SPAN]),[])
        with self.assertRaises(ValueError):
            views.eligible(registration(),[SPAN,SPAN])

    def test_never_ignore_registry_conflict_even_if_flags_wrong(self):
        for field, bad in dict(days=1, minute_delta=120, same_name=False, distance_m=1001,
                               complex=True, county_match=False, source="IA-IRWIN").items():
            row = registration()
            row["pair"][field] = bad
            with self.subTest(field=field), self.assertRaises(ValueError):
                views.eligible(row,[SPAN])
        with self.assertRaises(ValueError):
            views.eligible(dict(registration(),local="2018-06-19T13:42:44"),[SPAN])

    def test_second_ocr_bound_to_frame_and_crop(self):
        with TemporaryDirectory() as path:
            root = Path(path)
            stamps = root/"stamps"
            k = "a"*64
            name = k+"-2.png"
            row = json.dumps([name,"2018/06/19 13:42:44.51"])+"\n"
            stamps.write_text(row)
            crop = root/name
            crop.write_bytes(b"timestamp")
            frames = [[i,i,None,None] for i in range(11)]
            frames[2][2] = "2018-06-19T13:42:44.510"
            record = dict(frames=frames,checks={name:sha256(crop.read_bytes()).hexdigest()})
            samples = views.readings(stamps)
            self.assertEqual(views.verify_samples(k,record,root,samples),{name})
            with self.assertRaises(ValueError):
                views.verify_samples(k,record,root,{name:"2018-06-19T13:42:44.520"})
            crop.write_bytes(b"altered")
            with self.assertRaises(ValueError):
                views.verify_samples(k,record,root,samples)
            for value in (row+row,row.replace("06/19","02/30")):
                stamps.write_text(value)
                with self.assertRaises(ValueError):
                    views.readings(stamps)

    def test_do_not_use_ambiguous_clock_layout(self):
        a,b = (13,16,20),(13,16,25)
        reader = lambda value: SimpleNamespace(read=lambda _:value)
        cells = [(1,b""),(2,b"")]
        with patch.object(clocks,"band",return_value=None):
            self.assertEqual(clocks.choose(cells,{a: reader("x"), b: reader("y")}), (None,None))
            self.assertEqual(clocks.choose(cells[:1],{a:reader("x")}), (None,None))
            self.assertEqual(clocks.choose(cells,{a:reader(None)},{b:reader("x")})[0],b)

    def test_archive_container_is_not_inferred_from_filename(self):
        matroska = b"\x1a\x45\xdf\xa3"+b"\x42\x82\x88matroska"
        self.assertFalse(fetch.first.is_matroska(b"\x1a\x45\xdf\xa3"+b"M"*60+matroska))
        for raw,suffix in ((matroska,".mkv"), (b"1234ftypisom",".mp4")):
            with TemporaryDirectory() as folder:
                base = Path(folder)
                key = "a"*64
                info = SimpleNamespace(CRC=crc32(raw),header_offset=1,file_size=len(raw))
                args = base,None,(info,100),key,"g",False
                with patch.object(fetch.first,"read_one",return_value=raw) as attempt:
                    a = fetch.acquire_one(*args)
                    self.assertEqual(fetch.acquire_one(*args),a)
                    attempt.assert_called_once()
                    movie = base/(key+suffix)
                    self.assertEqual(movie.read_bytes(),raw)
                    movie.write_bytes(b"z"*len(raw))
                    with self.assertRaises(ValueError):
                        fetch.acquire_one(*args)
                    movie.unlink()
                    with self.assertRaises(ValueError):
                        fetch.acquire_one(*args)

    def test_review_collections_never_share_their_seal(self):
        self.assertNotEqual(review.ReviewViews.view_id,review.FollowupViews.view_id)
        self.assertFalse(review.FollowupViews.allow_model_access)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/"views.json").write_bytes(encode(dict(allow_model_access=True)))
            for loader in (review.load_views,review.load_followup):
                with self.assertRaises(ValueError):
                    loader(root,bytes(32),verify_bytes=False)

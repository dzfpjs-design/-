"""Public archive structure and the development/reserved boundary, without network calls."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scripts import fire_projectx_source as src, fire_projectx_frames as catalog

HEADER = b"""<annotations><meta><task><mode>interpolation</mode><size>5</size>
<start_frame>0</start_frame><stop_frame>4</stop_frame>
<original_size><width>100</width><height>50</height></original_size>
</task></meta><track id="1" label="Smoke" source="manual">"""
MARK = b'<box frame="3" outside="0" occluded="0" keyframe="1" xtl="10" ytl="15" xbr="20" ybr="25"/>'
FOOTER = b"</track></annotations>"


class ProjectXArchive(TestCase):
    def test_frame_number_coordinates_and_visibility(self):
        raw = HEADER + MARK.replace(b'frame="3"', b'frame="1"').replace(
            b'outside="0"', b'outside="1"'
        )
        raw += MARK.replace(b'frame="3"', b'frame="2"').replace(
            b'occluded="0"', b'occluded="1"'
        )
        size, shape, visible = catalog.label(raw + MARK + FOOTER)
        self.assertEqual((size, shape), (5, (100, 50)))
        self.assertEqual(visible, {3: [dict(box=[0.1, 0.3, 0.2, 0.5], keyframe=True)]})
        self.assertEqual(catalog.label(HEADER + FOOTER)[-1], {})

    def test_no_entities_duplicates_or_unmatched_indices(self):
        for bad in (
            MARK + MARK,
            MARK.replace(b'frame="3"', b'frame="5"'),
            MARK.replace(b'xbr="20"', b'xbr="101"'),
            b"<!DOCTYPE xml>",
        ):
            with self.assertRaises(ValueError):
                catalog.label(HEADER + bad + FOOTER)

    def test_only_real_frame_index_and_mp4(self):
        self.assertEqual(
            catalog.member("frames_100/20150401_A.mp4_frame_149.jpg"),
            ("20150401_A.mp4", 149),
        )
        for wrong in (
            "frames_100/../A.mp4_frame_1.jpg",
            "frames_100/A.mp4_frame_-1.jpg",
            "A.mp4_frame_2.jpg",
            "frames_100/A.mp4_frame_2.jpg.html",
        ):
            with self.assertRaises(ValueError):
                catalog.member(wrong)

    def test_year_boundary_does_not_claim_incident_or_onset(self):
        cases = [
            dict(year=year, day=f"{year}0701", first=first)
            for year, first in [(2016, 1), (2016, 0), (2017, None), (2018, 3)]
        ]
        summary = catalog.inventory(cases)
        self.assertEqual(summary["groups"]["reserved"]["clips"], 2)
        self.assertEqual(summary["groups"]["opened"]["prefix_days"], 1)
        self.assertEqual(summary["groups"]["opened"]["already_visible"], 1)
        self.assertIsNone(summary["independent_fires"])
        self.assertIsNone(summary["verified_capture_times"])
        self.assertFalse(summary["acceptance"] or summary["field_evidence"])

    def test_partial_ranges_never_synthesize_zero_bytes(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp)
            pieces = []
            for offset, data in [(4, b"abcd"), (8, b"efgh")]:
                f = path / str(offset)
                f.write_bytes(data)
                pieces.append((offset, offset + len(data), f, None))
            window = src.Window(pieces)
            window.seek(6)
            self.assertEqual(window.read(4), b"cdef")
            self.assertEqual(window.tell(), 10)
            window.seek(0)
            with self.assertRaises(ValueError):
                window.read(6)
            window.seek(10)
            with self.assertRaises(ValueError):
                window.read(5)

    def test_cached_chunk_recovery_and_wrong_hash(self):
        with (
            TemporaryDirectory() as tmp,
            patch.object(src, "fetch", return_value=b"abcd") as fetch,
        ):
            d = Path(tmp)
            src.chunk(d, 0, 4, "0.bin")
            src.chunk(d, 0, 4, "0.bin")
            fetch.assert_called_once()
            (d / "0.bin").write_bytes(b"efgh")
            with self.assertRaises(ValueError):
                src.chunk(d, 0, 4, "0.bin")
            with self.assertRaises(ValueError):
                src.chunk(d, 0, 4, "1.bin", "0" * 64)
            self.assertFalse((d / "1.bin").exists())

    def test_raw_pair_selection_one_per_prefix_day_excludes_repeated_opportunities(
        self,
    ):
        from scripts.fire_projectx_originals import subset

        rows = [
            dict(
                id=str(i),
                year=2016,
                day=str(i // 2),
                size=[1280, 720],
                video=[0, 100 - i],
            )
            for i in range(28)
        ]
        chosen = [dict(id=str(i), first_label=int(i > 2)) for i in range(28)]
        pairs = list(subset(rows, chosen))
        self.assertEqual(len(pairs), 10)
        self.assertEqual(len({x["day"] for x, _ in pairs}), 10)
        self.assertTrue(all(y["first_label"] and int(x["id"]) % 2 for x, y in pairs))
        with self.assertRaises(ValueError):
            list(subset([{**rows[-1], "year": 2017}], chosen))

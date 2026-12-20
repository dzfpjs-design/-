"""Use only metadata in unit tests. Do not fetch or expose any archived frames."""

from dataclasses import replace
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

try:
    from scripts import fire_archive_clock_review as clock
except ModuleNotFoundError as exc:
    if exc.name not in {"torch", "numpy", "cv2", "PIL", "scipy"}:
        raise
    raise unittest.SkipTest("needs offline dataset reader") from exc


class ClockReview(unittest.TestCase):
    def setUp(self):
        self.case = clock.CASES[0]
        time = datetime.fromisoformat("2021-07-07T14:44:24-07:00")
        self.row = dict(
            UniqueFireIdentifier=self.case.incident,
            IncidentName="BROILER",
            IrwinID="{" + self.case.irwin + "}",
            FireDiscoveryDateTime=int(time.timestamp() * 1000),
            IncidentTypeCategory="WF",
            POOState="US-CA",
            POOCounty=self.case.county,
            IsValid=1,
            CpxID=None,
        )

    def test_elapsed_capture_and_source_times_remain_separate(self):
        row = clock.match(self.case, [dict(attributes=self.row)])
        self.assertGreater(row["capture_span_s"], 40 * row["playback_s"])
        self.assertEqual(row["state_delta_s"], -864.0)
        self.assertLess(row["first_minus_federal_s"], 0)
        self.assertGreater(row["first_minus_state_s"], 0)
        self.assertIn("pending", row["assignment"])

    def test_no_ambiguous_or_unverified_match(self):
        record = dict(attributes=self.row)
        with self.assertRaises(ValueError):
            clock.match(self.case, [record, record])
        with self.assertRaises(ValueError):
            clock.match(replace(self.case, anchors=self.case.anchors[::-1]), [record])
        for field, value in (
            ("CpxID", "member"),
            ("POOCounty", "elsewhere"),
            ("IrwinID", "x"),
            ("IsValid", 0),
            ("FireDiscoveryDateTime", 0),
        ):
            with self.assertRaises(ValueError):
                clock.match(self.case, [dict(attributes={**self.row, field: value})])

    def test_wrong_bytes_never_reach_decoder(self):
        with TemporaryDirectory() as root:
            (Path(root) / Path(self.case.file).name).write_bytes(b"OggS")
            with self.assertRaisesRegex(ValueError, "Different media"):
                clock.probe(Path(root), self.case)

"""Archive integrity tests. No network calls or model execution."""
from datetime import datetime
from hashlib import sha256
from pathlib import Path
import json
import os
import tempfile
from unittest import TestCase, skipUnless
from unittest.mock import patch

from scripts import fire_raw_day as day


def sample(offset):
    return int(datetime.strptime(day.DATE, "%Y%m%d").replace(tzinfo=day.ZONE).timestamp()) + offset


def clock(*offsets):
    return "".join(f"{sample(offset)}.jpg\n" for offset in offsets).encode()


class TestRawDay(TestCase):
    def test_real_gaps_are_not_filled(self):
        self.assertEqual(day.clock(clock(13, 132, 10800-49), 1),
                         [sample(13), sample(132), sample(10800-49)])
        self.assertEqual(day.clock(clock(10800), 2), [sample(10800)])

    def test_reject_bad_quarter_duplicate_minutes_and_malformed_entries(self):
        for raw in (clock(-1), clock(86400), clock(10800), clock(12, 56),
                    clock(81, 12), b"bad.jpg", b""):
            with self.assertRaises(ValueError):
                day.clock(raw, 1)

    def test_reject_missing_or_repeated_frames_wrong_path_and_altered_pixels(self):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            filename = f"{day.GROUP}_Q1/frames/{sample(10)}.jpg"
            path = folder/filename
            path.parent.mkdir(parents=True)
            path.write_bytes(b"original")
            frame = dict(stamp=sample(10), group=day.GROUP, site=day.SITE, file=filename,
                         size=[1536, 1024], digest=sha256(b"original").hexdigest())
            day.verify_rows(folder, [frame], [sample(10)])
            for update in (dict(site="other"), dict(group="wrong"), dict(file="../file"),
                           dict(stamp=sample(80)), dict(truth=[]), dict(size=[1, 2])):
                with self.assertRaises(ValueError):
                    day.verify_rows(folder, [dict(frame, **update)], [sample(10)])
            with self.assertRaises(ValueError):
                day.verify_rows(folder, [frame], [sample(10), sample(70)])
            second = dict(frame, stamp=sample(70), file=filename.replace(str(sample(10)), str(sample(70))))
            with self.assertRaises(ValueError):
                day.verify_rows(folder, [frame, second], [sample(10), sample(70)])
            path.write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "mismatch"):
                day.verify_rows(folder, [frame], [sample(10)])

    def test_exclude_previous_site_date_or_digest_independently(self):
        with tempfile.TemporaryDirectory() as work, patch.object(day, "PREVIOUS", ("past.json",)):
            root = Path(work)
            previous = dict(stamp=sample(-86400), site="different", digest="old")
            for update in (dict(site=day.SITE), dict(stamp=sample(23)), dict(digest="new")):
                (root/"past.json").write_text(json.dumps([dict(previous, **update)]))
                with self.assertRaisesRegex(ValueError, "Previously"):
                    day.independent(root, [dict(digest="new")])

    @skipUnless(os.environ.get("GA_FIRE_RESEARCH"), "Private source media required")
    def test_real_camera_day_pins_and_prior_sources(self):
        result = day.audit(Path(os.environ["GA_FIRE_RESEARCH"]))
        self.assertEqual(result, dict(group="20261211_blkrc-n-mobo-c", frames=1440, missing_minutes=[],
                                      previous_images=15371, previous_stations=28, previous_dates=92))

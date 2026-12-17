"""Offline clock, timestamp provenance and archive safety regressions."""

from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scripts.fire_watchday import (
    DAY,
    ZONE,
    archive_files,
    fetch,
    publish,
    timestamps,
    verify,
)


def records(part=1):
    start = int(datetime(2026, 12, 3, 3 * (part - 1), tzinfo=ZONE).timestamp())
    return [f"{start + 60 * k + 6 + k % 2}.jpg".encode() for k in range(180)]


class WatchdayTest(TestCase):
    def test_original_seconds_including_jitter(self):
        raw = b"\n".join(records(8)) + b"\n"
        values = timestamps(raw, 8, DAY)
        self.assertEqual(len(values), 180)
        self.assertEqual(values[1] - values[0], 61)
        self.assertEqual(values[2] - values[1], 59)
        self.assertEqual(datetime.fromtimestamp(values[0], ZONE).hour, 21)

    def test_missing_swapped_duplicate_malformed_or_wrong_day_never_inferred(self):
        seq = records()
        for rows in (seq[1:], seq + [seq[0]], seq[::-1], [seq[1]] + seq[1:], [b"123.jpg"] + seq[1:]):
            with self.assertRaises(ValueError):
                timestamps(b"\n".join(rows), 1, DAY)
        with self.assertRaises(ValueError):
            timestamps(b"\n".join(seq), 1, "20261204")

    def test_no_current_or_arbitrary_download(self):
        self.assertEqual(len(list(archive_files(DAY))), 16)
        for day in ("../x", "today", "21000101", ""):
            with patch("requests.Session") as session:
                with self.assertRaises(ValueError):
                    fetch(Path("."), day)
                session.assert_not_called()

    def test_immutable_manifest_and_bad_archive(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / "inputs.json"
            publish(path, [dict(stamp=1)])
            publish(path, [dict(stamp=1)])
            with self.assertRaises(ValueError):
                publish(path, [dict(stamp=2)])
            for name, _ in archive_files(DAY):
                (root / name).write_bytes(b"untrusted")
            with self.assertRaises(ValueError):
                verify(root, DAY)

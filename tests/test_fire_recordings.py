"""Small offline checks. No download, media records or inference required."""
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from scripts import fire_recordings as rec


def sample(ticks=(0, 1, 2)):
    return dict(streams=[dict(time_base="1001/30000", avg_frame_rate="30000/1001",
                              width=320, height=240, codec_name="mjpeg",
                              duration_ts=3, nb_frames="3")],
                frames=[{"pts": t} for t in ticks])


class Recordings(unittest.TestCase):
    def test_fractional_rate_and_playback_duration(self):
        data, timestamps = rec.clocks(sample())
        self.assertEqual(timestamps, [0, 1, 2])
        self.assertEqual(data["off_cadence_steps"], 0)
        self.assertAlmostEqual(data["duration_seconds"], .1001)
        self.assertAlmostEqual(data["last_seconds"], .1001 * 2/3)
        self.assertTrue(data["frame_count_match"])

    def test_missing_frame_not_interpolated(self):
        value = sample((0, 2))
        value["frames"][-1] = dict(best_effort_timestamp=2)
        data, ticks = rec.clocks(value)
        self.assertFalse(data["frame_count_match"])
        self.assertEqual(data["estimated_pts"], 1)
        self.assertEqual(data["off_cadence_steps"], 1)
        self.assertEqual(ticks, [0, 2])

    def test_bad_clocks_block_publication(self):
        for ts in ((), (0, 0), (1, 0), (-1, 0)):
            with self.assertRaises(ValueError):
                rec.clocks(sample(ts))

    def test_expected_names_and_traversal(self):
        self.assertEqual(len(rec.MEMBERS), 22)
        self.assertEqual(sum(p.startswith("pos/") for p in rec.MEMBERS), 13)
        with tempfile.TemporaryDirectory() as folder:
            body = io.BytesIO()
            with zipfile.ZipFile(body, "w") as stream:
                for key in rec.MEMBERS | {"neg/", "pos/", "../outside.avi"}:
                    stream.writestr(key, b"")
            with self.assertRaisesRegex(ValueError, "Unexpected member"):
                rec.extract(Path(folder), body)

    def test_cache_requires_closed_checksums(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / rec.NAME
            rec.save(path, b"tampered")
            with patch.object(rec, "download", side_effect=AssertionError("unexpected network")):
                with self.assertRaisesRegex(ValueError, "Changed archive"):
                    rec.archive(Path(folder))
            with self.assertRaisesRegex(ValueError, "Existing file"):
                rec.save(path, b"another")

    def test_license_source_record_must_match(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            rec.save(folder / "record.json", {"files": [{"key": rec.NAME}],
                     "metadata": {"license": {"id": "not-cc-by-4.0"}}})
            with self.assertRaisesRegex(ValueError, "Catalog mismatch"):
                rec.metadata(folder)

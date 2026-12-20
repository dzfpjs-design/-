"""Guard the two follow-up scans, missing data and historical evidence boundaries."""
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from scripts import fire_night_revisit_ext as ext


ROW = dict(x=3074, y=4525, stamp="2020-01-01T12:58:47+00:00",
           status="usable", previous_hot="2020-01-01T12:48:47+00:00")


def reading(minutes, hot=True, quality="usable", light="night"):
    return dict(observed_at=f"2020-01-01T13:{minutes:02}:47+00:00", anomaly=hot,
                quality=quality, daylight=light)


class NightFollowupTests(unittest.TestCase):
    def test_stops_at_first_real_return(self):
        result = ext.follow(ROW, [reading(8), reading(18)])
        self.assertEqual(result["readings"], [reading(8)])
        self.assertEqual(result["status"], "later_hot")
        self.assertEqual(result["interrupted"], ROW["stamp"])
        self.assertEqual(result["last_hot"], ROW["previous_hot"])

    def test_never_uses_third_or_skips_gap(self):
        readings = [reading(8, False), reading(18, False), reading(28)]
        result = ext.follow(ROW, readings)
        self.assertEqual(result["status"], "two_without_signal")
        self.assertEqual(result["readings"], readings[:2])
        self.assertEqual(ext.follow(ROW, [reading(18)])["status"], "interrupted")
        self.assertEqual(ext.follow(ROW, [])["status"], "pending")
        self.assertEqual(ext.follow(ROW, [reading(8, light="day")])["status"], "illumination_change")

    def test_unknown_not_used_as_negative_or_hot(self):
        for quality in ("possibly_obscured", "missing", "fixed_source", "suspect"):
            with self.subTest(quality=quality):
                pair = [reading(8, None, quality), reading(18, False)]
                self.assertEqual(ext.follow(ROW, pair)["status"], "uncertain")

    def test_missing_archive_blocks_replay(self):
        with patch.object(ext.trial.groups.replay, "_cell_inputs", return_value=(None, {}, [], ["B13"])):
            with self.assertRaisesRegex(FileNotFoundError, "B13"):
                ext.replay(Path("."), "comparison_1", [ROW])

    def test_source_list_is_closed(self):
        self.assertEqual(len(ext.HASHES), 4)
        with self.assertRaises(KeyError):
            ext.source("2020-01-01", "1320", 13)
        with self.assertRaises(ValueError):
            ext.source("2020-01-03", "1250", 8)

    @unittest.skipUnless(os.getenv("GA_NIGHT_EXT"), "Requires local January development replay")
    def test_frozen_january_replay(self):
        root = Path(os.environ["GA_NIGHT_EXT"])
        result = ext.checked(root / "comparison-ext.json",
                             "e92ab4f2cc2dd95e6f8bee36fb91384a963129f1124c1a846c500c79d6aa27c6")
        data = ext.checked(root / "observations.json", result["outcome"])
        plan = ext.checked(root / "requests.json", data["plan"])
        self.assertEqual(plan["queue"], ext.QUEUE)
        for record in (result, data, plan):
            self.assertFalse(record["field_evidence"] or record["acceptance"])
        for key, cells, attempts, hot, supported in (("comparison_1", 3, 5, 1, 1),
                                                      ("comparison_2", 7, 9, 6, 3)):
            with self.subTest(key=key):
                observed = ext.replay(root / "scans", key, plan["jobs"][key])
                self.assertEqual(json.loads(json.dumps(observed)), data["observations"][key])
                summary = result["results"][key]
                self.assertEqual((summary["cells"], summary["attempts"], summary["state"]["later_hot"],
                                  summary["supported_with_later_heat"]), (cells, attempts, hot, supported))


if __name__ == "__main__":
    unittest.main()

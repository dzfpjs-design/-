"""Offline cloud interruptions, true acquisition clocks and original evidence separation."""

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import unittest

from scripts import fire_ahi_night as trial, fire_ahi_night_revisit as revisit


START = datetime(2020, 1, 1, tzinfo=timezone.utc)


def scan(seconds, active=False, **changes):
    row = dict(observed_at=(START + timedelta(seconds=seconds)).isoformat(),
               daylight="night", anomaly=active, quality="usable")
    return {**row, **changes}


def cloud(end, **changes):
    return {**dict(ecm=3, ecm_quality=0, utc=end["observed_at"]), **changes}


def request(x, y, **changes):
    return {**dict(x=x, y=y, previous_hot=scan(600)["observed_at"], stamp=scan(1200)["observed_at"],
                   primary=False, spectral=False, cloud=True), **changes}


class NightCheck(unittest.TestCase):
    def test_only_a_prior_anomaly_can_enable_the_same_pixel_check(self):
        end = scan(1200)
        earlier, recent = scan(0, True), scan(600, True)
        self.assertEqual(trial.interrupted([earlier, recent, end], cloud(end)), recent["observed_at"])
        self.assertIsNone(trial.interrupted([scan(0), scan(600), end], cloud(end)))
        self.assertIsNone(trial.interrupted([earlier, scan(600), end], cloud(end, ecm_quality=1)))
        self.assertIsNone(trial.interrupted([earlier, scan(600), end], cloud(end, ecm=0)))
        self.assertEqual(trial.interrupted([earlier, scan(600), end], cloud(end)), earlier["observed_at"])

    def test_no_daytime_current_alarm_water_or_fixed_replacement(self):
        start = [scan(0, True), scan(600, True)]
        for end in [scan(1200, True), scan(1200, daylight="day"), scan(1200, daylight="twilight"),
                    scan(1200, quality="fixed_source"), scan(1200, quality="suspect"),
                    scan(1200, quality="missing"), scan(1200, quality="insufficient_background")]:
            self.assertIsNone(trial.interrupted(start + [end], cloud(end)))
        shaded = scan(1200, quality="possibly_obscured")
        self.assertEqual(trial.interrupted(start + [shaded], cloud(shaded, ecm=0)), start[1]["observed_at"])

    def test_misalignment_or_missing_scan(self):
        frames = [scan(0, True), scan(600), scan(1200)]
        with self.assertRaises(ValueError):
            trial.interrupted(frames, cloud(frames[1]))
        with self.assertRaises(ValueError):
            trial.interrupted(frames[:2], cloud(frames[1]))
        for middle in [scan(600, quality="missing"), scan(600, quality="fixed_source"),
                       scan(600, daylight="day"), scan(670), scan(0)]:
            self.assertIsNone(trial.interrupted([frames[0], middle, frames[2]], cloud(frames[2])))

    def test_no_duplicate_spectral_or_primary_request(self):
        rows = [request(1, 1), request(1, 2), request(2, 3),
                request(2, 2, primary=True), request(2, 1, spectral=True)]
        self.assertEqual(revisit.targets(rows), [[(1, 1), (1, 2)], [(2, 3)]])
        with self.assertRaises(ValueError):
            revisit.targets(rows * 2)

    def test_later_signal_is_dated_only_at_the_real_scan(self):
        item = request(1, 1)
        later = [scan(1800), scan(2400, True)]
        result = revisit.recover(item, later)
        self.assertEqual(result["status"], "later_hot")
        self.assertEqual(result["attempts"][-1], later[1]["observed_at"])
        self.assertNotIn(item["stamp"], result["attempts"])
        self.assertEqual(len(revisit.recover(item, [scan(1800, True), scan(2400)])["attempts"]), 1)
        self.assertEqual(revisit.recover(item, [scan(1800), scan(2400), scan(3000, True)])["status"],
                         "two_without_signal")

    def test_uncertain_and_not_observed_are_not_hits(self):
        item = request(1, 1)
        for result, steps in [
            ("pending", []), ("pending", [scan(1800)]),
            ("uncertain", [scan(1800), scan(2400, quality="possibly_obscured")]),
            ("interrupted", [scan(1200, True)]), ("interrupted", [scan(2400, True)]),
            ("illumination_change", [scan(1800, True, daylight="day")]),
        ]:
            self.assertEqual(revisit.recover(item, steps)["status"], result)

    def test_review_preserves_primary_denominator_and_distinguishes_unknowns(self):
        row = request(1, 1)
        ref = dict(x=1, y=1, reference_count=3, alert=False, revisit=False,
                   cloudy=True, adjacent=True, utc=row["stamp"])
        a = trial.evaluate([row], [ref])
        self.assertEqual((a["reference"], a["primary_hits"], a["additional_reference"]), (1, 0, 1))
        b = trial.evaluate([row], [dict(ref, reference_count=0)])
        self.assertEqual((b["reference"], b["primary_hits"], b["additional_without_exact_support"]), (0, 0, 1))

    @unittest.skipUnless(os.getenv("GA_AHI_NIGHT"), "requires the opened night replay")
    def test_replay_archive_and_cross_process_provenance(self):
        source = Path(os.environ["GA_AHI_NIGHT"])

        def load(name, expected):
            raw = (source / ("night-" + name + ".json")).read_bytes()
            self.assertEqual(sha256(raw).hexdigest(), expected)
            value = json.loads(raw)
            self.assertFalse(value["field_evidence"] or value["acceptance"])
            return value

        report = load("results", "8e742d423b4c085d0930150e645d3fb1007d770efa5e2ea671808e329aa244f3")
        replay = load("recovery", "ce627ec7cf5a217eb31362abafd7526b84cb173e6db1d6ad807af866f69b5007")
        outcome = load("follow", replay["outcome"])
        queue = load("queue", outcome["plan"])
        predictions = load("predictions", queue["prediction"])
        self.assertEqual(report["prediction"], queue["prediction"])
        self.assertEqual(predictions["sources"]["fire_ahi_night.py"],
                         sha256(Path(trial.__file__).read_bytes()).hexdigest())
        self.assertEqual(queue["source"], sha256(Path(revisit.__file__).read_bytes()).hexdigest())
        main = report["metrics"]["development"]["region"]
        self.assertEqual((main["reference"], main["primary_hits"], main["reference_parts"]), (22, 0, 2))
        self.assertEqual(main["additional_reference"], 4)
        self.assertEqual(sum(s["ocean"]["additional"] for s in report["metrics"].values()), 0)
        self.assertEqual(report["diagnostic"]["by_time"], dict(before_after=4, none_after=3, none_none=15))
        for key, rows in outcome["decisions"].items():
            self.assertEqual(len(rows), report["metrics"][key]["region"]["additional"])
            for r in rows:
                self.assertLess(trial.when(r["last_hot"]), trial.when(r["interrupted"]))
                self.assertTrue(all(trial.when(t) > trial.when(r["interrupted"]) for t in r["attempts"]))
                if key != "development":
                    self.assertEqual(r["status"], "pending")

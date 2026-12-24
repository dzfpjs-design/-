from datetime import datetime, timezone
import os
from unittest import TestCase, skipUnless
from uuid import UUID

from scripts.fire_cohort_inventory import clock, inventory, report, version_window


class Cohort(TestCase):
    @skipUnless(os.getenv("GA_FIRE_BOUNDARY_ROOT"), "Needs both dated catalogues")
    def test_previous_exposures_are_reconciled_before_dating_any_new_group(self):
        from pathlib import Path
        from scripts.fire_blind_infer import digest
        from scripts.fire_cohort_inventory import TIMING_PIN, boundary_timing
        data = boundary_timing(Path(os.environ["GA_FIRE_BOUNDARY_ROOT"]))
        self.assertEqual(digest(data),TIMING_PIN)
        self.assertEqual((data["prior_projected_groups"],data["additional_groups"],
                          data["joint_groups"],data["groups_after_release"]),(34,5,39,24))
        self.assertEqual(sum((not d["shared_with_prior"]) and d["group_after_release"]
                             for d in data["views"].values()),15)

    def test_timing_strata_count_shared_and_uncertain_views_without_positive_only_filter(self):
        from scripts.fire_cohort_inventory import timing_strata
        from scripts.fire_cohort_land import score_bins
        timing = dict(views={k:dict(shared_with_prior=k!="a",group_after_release=k!="c")
                             for k in "abc"})
        review = dict(cases=[dict(id=k,source_sha256=k,answer=dict(verdict="uncertain"))
                             for k in "abc"])
        scored = dict(mode="reviewed",acceptance=False,details={})
        report = timing_strata(timing,review,scored)
        self.assertFalse(report["training_overlap_cleared"])
        self.assertEqual(set(report["by_timing"]),{"new_after","shared_after","shared_unconfirmed"})
        self.assertEqual(report["by_timing"]["new_after"]["status"],{"uncertain":1})
        for bad in ({"group":["a","b"]},{"group":["a","b","b"]},{"group":["a","b","z"]}):
            with self.assertRaises(ValueError):
                score_bins(bad,review,scored)

    def setUp(self):
        self.captures, self.parents, self.records = {}, {}, []
        self.extras, self.ids, self.days = [], set(), set()
        self.midnight = int(datetime(2020, 1, 2, tzinfo=timezone.utc).timestamp())
        for index, source in enumerate("abc", 1):
            uid = str(UUID(int=index))
            self.captures[source] = dict(identity=uid, station=source, block=index,
                                         dispatch=source, epochs=list(range(
                                             self.midnight-600, self.midnight+601, 60)))
            self.parents[source] = dict(identity=uid, station=source, old=index, block=index,
                                        others=set(), unplaced=set())
            self.records.append(dict(IrwinID=uid, UniqueFireIdentifier=source,
                                     IsValid=1, CpxID=None, IncidentTypeCategory="WF",
                                     FireDiscoveryDateTime=self.midnight*1000))

    def summary(self):
        return inventory(self.captures, self.parents, self.extras,
                         (self.ids, set(), self.days), self.records)

    def test_cross_midnight_day_and_neighbor_propagation(self):
        self.days.add(("a", "2020-01-02"))
        self.parents["a"]["others"].add(self.parents["b"]["identity"])
        self.parents["c"]["block"] = self.parents["b"]["block"]
        result = self.summary()
        self.assertEqual(result["group_sizes"], {"3": 1})
        self.assertEqual(result["known_exclusions"], 3)
        self.assertEqual(result["camera_days"], 6)
        self.assertTrue(result["clips"]["a"]["camera_day_overlap"])
        self.assertFalse(result["clips"]["c"]["camera_day_overlap"])
        self.assertIsNone(result["independent_fires"])

    def test_model_cutoff_applies_to_all_related_records_and_views(self):
        self.parents["a"]["block"] = self.parents["b"]["block"]
        registry = {r["IrwinID"]:r for r in self.records}
        self.parents["b"]["unplaced"].add("other")
        cutoff = self.midnight - 900
        registry["other"] = {"FireDiscoveryDateTime":cutoff*1000}
        clips = self.summary()["clips"]
        def screen():
            return version_window(self.captures, self.parents, self.extras,
                                  registry, clips, cutoff)
        self.assertEqual(screen()["first_frame_later"], 3)
        self.assertEqual(screen()["views_in_later_components"], 1)
        self.extras.append(("c","other-angle",{("x","2020-01-01")}))
        self.assertEqual(screen()["later_components"], 0)

    def test_unlocated_is_not_a_link_or_a_positive(self):
        self.parents["a"]["unplaced"].add(self.parents["b"]["identity"])
        self.ids.add(self.parents["a"]["identity"])
        self.assertEqual(self.summary()["known_exclusions"], 1)
        self.ids.add(self.parents["b"]["identity"])
        self.assertTrue(self.summary()["clips"]["a"]["unlocated_overlap"])
        self.assertIsNone(self.summary()["first_smoke"])

    def test_extra_camera_day_connects_before_screening(self):
        self.extras.append(("c", "extra", {("b", "2020-01-01")}))
        self.days.add(("b", "2020-01-01"))
        result = self.summary()
        self.assertEqual(result["registrations"], 3)
        self.assertEqual(result["known_exclusions"], 2)
        self.assertTrue(result["clips"]["c"]["extra_day_overlap"])
        self.extras *= 2
        with self.assertRaises(ValueError):
            self.summary()

    def test_registration_and_clock_binding(self):
        self.records[1]["UniqueFireIdentifier"] = "unknown"
        with self.assertRaises(ValueError):
            self.summary()
        result = clock([-600, -61, -1, 60, 600], 0)
        self.assertEqual((result["max_gap_pm60"], result["max_gap_pm600"]), (61, 540))
        with self.assertRaises(ValueError):
            clock([-600, 0, 0, 600], 0)

    @skipUnless(os.getenv("GA_FIRE_OPENED_ROOT"), "Needs archive clocks and opened inventories")
    def test_locked_metadata_only(self):
        summary = report(os.environ["GA_FIRE_OPENED_ROOT"])
        self.assertEqual((summary["original_views"], summary["registrations"],
                          summary["extra_views"]), (113, 113, 13))
        self.assertEqual((summary["archive_groups"], summary["dependency_groups"]), (41, 40))
        self.assertEqual(summary["max_gap_pm60"], {"60": 32, "61": 57, "62": 19, "63": 5})
        self.assertEqual((summary["known_exclusions"], summary["no_other_candidates"]), (0, 43))

        for key in ("field_evidence", "training_overlap_cleared", "acceptance"):
            self.assertIs(summary[key], False)

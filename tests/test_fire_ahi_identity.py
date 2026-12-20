"""Original alert identities survive supplemental overlap and late scans."""

from hashlib import sha256
import json
import os
from pathlib import Path
import unittest

from scripts import fire_ahi_identity as layer


class Identity(unittest.TestCase):
    def test_bridge_across_scans_cannot_merge_or_double_assign(self):
        a, b = (0, 1, 3), (10, 4, 3)
        original = {a, b}
        union = original | {(0, 2, 3), (10, 3, 3)}
        plan = layer.partition(original, union)
        self.assertEqual(len(plan["original"]), 2)
        self.assertEqual(plan["supplemental"], [dict(
            kind="shared", contacts=[a, b], cells=[(0, 2, 3), (10, 3, 3)])])
        stats = layer.metrics(original, original, union, plan)
        self.assertEqual(stats["merged_matches"], 1)
        self.assertEqual(stats["attributed"]["keeping_pairs"], 2)
        self.assertEqual(stats["including_review"]["maximum"], 2)

    def test_anchor_ignores_earlier_supplement(self):
        main = {(10, 2, 3), (10, 2, 4)}
        other = {(0, 2, 3), (0, 2, 4)}
        plan = layer.partition(main, main | other)
        self.assertEqual(plan["original"], layer.partition(main, main)["original"])
        self.assertEqual(plan["supplemental"][0]["contacts"], [(10, 2, 3)])
        self.assertEqual(plan["supplemental"][0]["kind"], "attached")

    def test_twenty_minute_gap_and_diagonal_are_review_only(self):
        main = {(0, 3, 3)}
        extras = {(20, 3, 3), (0, 4, 4)}
        plan = layer.partition(main, main | extras)
        self.assertEqual(len(plan["supplemental"]), 2)
        self.assertTrue(all(v["kind"] == "review" for v in plan["supplemental"]))
        metrics = layer.metrics(main | extras, main, main | extras, plan)
        self.assertEqual(metrics["original_alerts"], 1)
        self.assertEqual(metrics["attributed"]["keeping_pairs"], 1)
        self.assertEqual(metrics["including_review"]["keeping_pairs"], 3)

    def test_empty_primary_can_only_offer_review(self):
        extra = {(0, 1, 1), (10, 1, 1)}
        layers = layer.partition(set(), extra)
        self.assertFalse(layers["original"])
        self.assertEqual(len(layers["supplemental"]), 1)
        self.assertEqual(layers["supplemental"][0]["kind"], "review")

    def test_modified_plan_and_lost_alert_fail_closed(self):
        base = {(0, 1, 1)}
        with self.assertRaises(ValueError):
            layer.partition(base, set())
        extra = {(0, 4, 4)}
        plan = layer.partition(base, base | extra)
        plan["supplemental"][0]["kind"] = "attached"
        with self.assertRaises(ValueError):
            layer.metrics(base, base, base | extra, plan)

    @unittest.skipUnless(os.getenv("GA_AHI_IDENTITY"), "requires private open AHI replay")
    def test_replay_evidence_is_unique_and_continuity_is_a_subset(self):
        path = Path(os.environ["GA_AHI_IDENTITY"])
        results = json.loads((path / "identity.json").read_bytes())
        raw = (path / "identity-layers.json").read_bytes()
        self.assertEqual(sha256(raw).hexdigest(), results["layers"])
        cases = json.loads(raw)
        self.assertEqual(cases["source"], sha256(Path(layer.__file__).read_bytes()).hexdigest())
        for day, branches in cases["days"].items():
            coverage = {}
            for key, branch in branches.items():
                positions = [tuple(p) for part in branch.values() for group in part for p in group["cells"]]
                self.assertEqual(len(positions), len(set(positions)))
                coverage[key] = set(positions)
            self.assertLessEqual(coverage["continuous"], coverage["current"])
            if day == "2020-01-04":
                m = results["results"][day]
                self.assertEqual(m["current"]["attributed"]["keeping_pairs"], 14)
                self.assertEqual(m["continuous"]["attributed"]["keeping_pairs"], 12)
                self.assertEqual(m["continuous"]["including_review"]["keeping_pairs"], 13)
                primary = {tuple(x) for r in branches["current"]["original"] for x in r["cells"]}
                pending = {tuple(x) for r in branches["continuous"]["supplemental"]
                           if r["kind"] == "review" for x in r["cells"]}
                self.assertEqual((len(pending), len(pending & primary)), (13, 9))

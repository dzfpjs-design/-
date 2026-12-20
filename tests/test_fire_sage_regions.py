"""Offline region and replay invariants. No field connector or label corpus is opened."""

from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from scripts import fire_sage_regions as regions
from scripts import fire_sage_region_score as policies
from scripts import fire_sage_watch as watch
from scripts import fire_sage_watch_score as workload
from scripts.fire_blind_infer import digest, freeze
from scripts.fire_sage import TILES, box

TILE = [0.25, 0.25, 0.5, 0.5]
MARK = [0.3, 0.3, 0.4, 0.4]


def predictions(p=0.5, second=None):
    return {
        m: {"raccoon": [p, MARK], "quokka": [p, second or MARK]} for m in regions.SCALES
    }


class NativeRegions(TestCase):
    def test_window_on_all_edges_roundtrips_without_stretch_or_padding(self):
        for i in range(len(TILES)):
            x, y, u, v = box(i)
            for w, h in ((1536, 1024), (3073, 1999)):
                for scale in (1.5, 3.0):
                    a, b, c, d = regions.crop([x, y, u, v], w, h, scale)
                    self.assertEqual(c - a, d - b)
                    self.assertTrue(0 <= a < c <= w and 0 <= b < d <= h)
                    px, py = (x + u) * w / 2, (y + v) * h / 2
                    proposal = [
                        (px - a - 4) / (c - a),
                        (py - b - 5) / (d - b),
                        (px - a + 4) / (c - a),
                        (py - b + 5) / (d - b),
                    ]
                    score, actual = regions.select(
                        [[0.88, proposal]], (a, b, c, d), w, h, [x, y, u, v]
                    )
                    self.assertEqual(score, 0.88)
                    for one, two in zip(
                        actual,
                        [(px - 4) / w, (py - 5) / h, (px + 4) / w, (py + 5) / h],
                        strict=True,
                    ):
                        self.assertAlmostEqual(one, two)

    def test_no_external_center_or_internal_cut_and_first_supported_wins(self):
        rows = [
            [0.92, [0.7, 0.7, 0.9, 0.9]],
            [0.84, [0, 0.33, 0.48, 0.52]],
            [0.74, MARK],
            [0.62, [0.32, 0.3, 0.39, 0.4]],
        ]
        self.assertEqual(
            regions.select(rows, (200, 200, 600, 600), 1000, 1000, TILE),
            [0.74, [0.32, 0.32, 0.36, 0.36]],
        )
        self.assertIsNone(
            regions.select(rows[:2], (200, 200, 600, 600), 1000, 1000, TILE)
        )
        self.assertEqual(
            regions.select([rows[1]], (0, 0, 400, 400), 1000, 1000, [0, 0, 0.25, 0.25])[
                0
            ],
            0.84,
        )
        with self.assertRaises(ValueError):
            regions.select([[0.5, [0.3, 0.3, 1.2, 0.6]]], (0, 0, 1, 1), 1, 1, TILE)

    def test_agreement_uses_distinct_models_or_scales_at_fixed_cutoff(self):
        cases = predictions(0.5, [0.1, 0.1, 0.2, 0.2])
        self.assertEqual(policies.predict(cases, "raccoon-near"), MARK)
        self.assertIsNone(policies.predict(cases, "both-models"))
        self.assertEqual(policies.predict(cases, "both-scales"), MARK)
        cases["wide"]["raccoon"][0] = 0.49
        self.assertIsNone(policies.predict(cases, "both-scales"))
        self.assertIsNone(policies.predict(None, "raccoon-near"))
        self.assertIsNone(policies.predict(predictions(0.499), "quokka-wide"))
        self.assertIsNone(policies.predict(predictions(), "baseline"))

    def test_existing_alarms_and_operator_requests_never_move(self):
        for alarm in (True, False):
            current = dict(alarm=alarm, response=True, box=[0, 0, 1, 1])
            self.assertIs(policies.followup({"temporal": current}, MARK), current)
        pending = dict(alarm=False, response=False, box=None)
        self.assertIs(policies.followup({"temporal": pending}, None), pending)
        extra = policies.followup({"temporal": pending}, MARK)
        self.assertTrue(extra["response"])
        self.assertFalse(extra["alarm"] or pending["response"])

    def test_minutes_and_interference_are_not_counted_as_fire_events(self):
        def pair(stamp, base, flag, group="x"):
            return (
                dict(
                    stamp=stamp,
                    key=digest([stamp, group]),
                    group=group,
                    dual=base,
                    alarm=base,
                ),
                dict(
                    key=digest([stamp, group]),
                    paired=flag,
                    box=TILE if flag else None,
                    scores=predictions() if flag else None,
                ),
            )

        rows = [
            pair(1, True, True),
            pair(301, False, True),
            pair(602, False, True),
            pair(620, False, False),
            pair(625, False, True, "y"),
        ]
        before = deepcopy(rows)
        stats = workload.summarize(rows, "raccoon-near")
        self.assertEqual((stats["frames"], stats["paired"], stats["added"]), (5, 4, 3))
        self.assertEqual(
            (stats["original"], stats["total"], stats["spans"], stats["new_spans"]),
            (1, 4, 3, 2),
        )
        self.assertEqual(before, rows)

    def test_partial_or_swapped_blocks_cannot_be_scored(self):
        group = [(None, dict(digest=digest(1)), None)]
        rows = [dict(key=digest(1), paired=False, box=None, scores=None)]
        with TemporaryDirectory() as d:
            folder = Path(d)
            self.assertIsNone(watch.load(folder, 0, "run", group))
            result = dict(rows=rows, checksum=digest(["run", 0, rows]))
            freeze(folder / "0000.json", result)
            self.assertEqual(rows, watch.load(folder, 0, "run", group))
            with self.assertRaises(ValueError):
                watch.load(folder, 0, "other", group)
            rows[0]["paired"] = True
            (folder / "0000.json").write_text(json.dumps(result))
            with self.assertRaises(ValueError):
                watch.load(folder, 0, "run", group)

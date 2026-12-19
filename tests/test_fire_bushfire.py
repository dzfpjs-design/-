"""No live service, field credentials or future dates are used by these checks."""

from collections import Counter
from datetime import datetime
import importlib.util
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import fire_bushfire as study
from scripts.fire_bushfire import archive, replay


def utc(stamp):
    return int(datetime.fromisoformat(stamp + "+00:00").timestamp())


def sample(**more):
    return dict(
        dict(at=utc("2020-01-08T13:01"), lon=148.2, lat=-36.2, scan=1.0, track=1.0),
        **more,
    )


def forest(state="nsw", id=1, ring=None, **overrides):
    from shapely.geometry import shape
    from pyproj import Geod

    geom = dict(
        type="Polygon",
        coordinates=ring
        or [
            [(148, -37), (149, -37), (149, -36), (148, -36), (148, -37)],
            [
                (148.4, -36.6),
                (148.4, -36.4),
                (148.6, -36.4),
                (148.6, -36.6),
                (148.4, -36.6),
            ],
        ],
    )
    ha = abs(Geod(ellps="WGS84").geometry_area_perimeter(shape(geom))[0]) / 10000
    if state == "vic":
        fields = dict(
            FIREKEY="X",
            FIRE_NO="02",
            FIRETYPE="Bushfire",
            SEASON=2020,
            START_DATE_INT=20200108,
            UC_DATE=None,
            EVENT_ID=None,
            OPS_ID=None,
            AREA_HA=ha,
            NAME="F",
        )
    else:
        fields = dict(
            FireYear=201920,
            FireType=1,
            AreaHa=ha,
            FireNo="X",
            FireName="F",
            StartDate=utc("2020-01-08T00:00") * 1000,
            EndDate=utc("2020-01-10T00:00") * 1000,
        )
    return (
        state,
        dict(properties=dict(fields, OBJECTID=id, **overrides), geometry=geom),
    )


@unittest.skipUnless(
    importlib.util.find_spec("pyproj") and importlib.util.find_spec("shapely"),
    "Offline geometry extras",
)
class Footprints(unittest.TestCase):
    def test_hole_exact_edge_and_pixel_uncertainty(self):
        at = study.Inventory([forest()]).locate
        self.assertEqual(at(sample(lon=148.5, lat=-36.5))["status"], "outside")
        self.assertEqual(at(sample(lon=148))["status"], "boundary")
        self.assertTrue(at(sample(lon=148.001))["edge"])
        self.assertFalse(at(sample())["edge"])

    def test_invalid_ring_repair_keeps_disjoint_areas(self):
        geom = dict(
            type="Polygon", coordinates=[[(0, 0), (1, 1), (0, 1), (1, 0), (0, 0)]]
        )
        poly, repaired = study.polygon(geom)
        self.assertTrue(repaired and poly.is_valid)
        self.assertAlmostEqual(poly.area, 0.5)

    def test_australian_summer_midnight_and_open_date(self):
        at = study.Inventory([forest()]).locate
        self.assertEqual(
            at(sample(at=utc("2020-01-08T12:59")))["status"], "boundary_day"
        )
        self.assertEqual(at(sample())["status"], "within_dates")
        self.assertEqual(
            at(sample(at=utc("2020-01-09T13:00")))["status"], "boundary_day"
        )
        self.assertEqual(
            at(sample(at=utc("2020-01-10T13:00")))["status"], "date_mismatch"
        )
        self.assertEqual(
            study.Inventory([forest("vic")]).locate(sample())["status"], "open_end"
        )

    def test_interstate_overlap_never_uses_record_order(self):
        for features in ([forest(), forest("vic")], [forest("vic"), forest()]):
            pt = study.Inventory(features).locate(sample())
            self.assertEqual(pt["status"], "overlap")
            self.assertIsNone(pt["uid"])
        self.assertEqual(
            study.Inventory([forest(), forest(id=2)]).locate(sample())["uid"], "nsw-X"
        )
        with self.assertRaises(ValueError):
            study.Inventory([forest(), forest(id=2, FireName="G")])

    def test_exclusions(self):
        for fields, reason in [
            ({"FireNo": ""}, "no_id"),
            ({"FireType": 2}, "planned"),
            ({"FireName": "Complex 1"}, "complex"),
            ({"AreaHa": 1}, "area"),
            ({"StartDate": None}, "bad_date"),
        ]:
            v = study.Inventory([forest(**fields)]).locate(sample())
            self.assertEqual(v["status"], reason)
            self.assertIsNone(v["uid"])


def cell(x):
    return dict(
        x=x,
        y=1,
        primary_pair=True,
        combined_pair=True,
        rolling_pair=True,
        history=[],
        raw=[dict(uid="nsw-X", status="within_dates", edge=False, repaired=False)],
    )


def scene():
    return dict(
        scans=["1150", "1200", "1210"],
        primary=[[1, 1], [4, 1], [7, 1]],
        earlier=[[1, 1, ["1150"]], [4, 1, ["1200"]], [7, 1, ["1150", "1200"]]],
        parts=[dict(cells=[cell(x)]) for x in (1, 4, 7)],
    )


class Association(unittest.TestCase):
    def test_mixed_and_different_ids_cannot_be_sent_to_a_single_case(self):
        c = cell(1)
        q = dict(c["raw"][0], uid="nsw-Y")
        c["raw"].append(q)
        self.assertEqual(study.component([c])["status"], "mixed")
        q.update(uid=None, status="boundary_day")
        self.assertIsNone(study.component([c])["uid"])

    def test_rollup_counts_unique_ids_and_distinct_days(self):
        item = dict.fromkeys((*study.METHODS, "repaired", "edge"), False)
        item.update(uid="nsw-X", raw=3)
        later = dict(item, primary=True)
        days = [dict(day="2", parts=[later, later]), dict(day="1", parts=[item])]
        report = study.aggregate(study.by_fire(days, {"nsw-X": {}}))
        self.assertEqual(
            [
                report[k]
                for k in ("ids", "appearances", "repeated", "primary", "first_primary")
            ],
            [1, 2, 1, 1, 0],
        )

    def test_persistence_requires_adjacent_scans_at_same_pixel(self):
        s = scene()
        c = Counter()
        study.persistence(s, c)
        self.assertEqual((c["two_cells"], c["three_cells"]), (2, 1))
        self.assertEqual(
            [(it["two"], it["three"]) for it in s["parts"]],
            [(False, False), (True, False), (True, True)],
        )
        for update in (
            dict(scans=["1130", "1200", "1210"]),
            dict(earlier=[[1, 1, ["1200", "1200"]]]),
            dict(parts=list(reversed(s["parts"]))),
        ):
            with self.assertRaises(ValueError):
                study.persistence(dict(s, **update), Counter())

    def test_reject_time_mismatch_and_duplicates_on_coincident_grid(self):
        spec = ("2020-01-09", "A", [], "1200", "1220")
        row = [
            "-36.2",
            "148.2",
            0,
            1,
            1,
            spec[0],
            "1210",
            "A",
            0,
            65,
            0,
            0,
            4.0,
            0,
            "0",
        ]
        t = datetime.fromisoformat("2020-01-09T12:10+00:00")
        x, _, y, _ = replay.data.AREA
        with patch.object(replay.data, "grid_cell", return_value=(x, y)):
            base = type("Base", (), {"projection": None})
            for rows, labels in (
                ([row], [(t, 4)]),
                ([row, row], [(t, 4), (t, 4)]),
                ([row], [(t.replace(minute=11), 4)]),
            ):
                args = rows, spec, base, {(x, y): labels}
                if len(rows) == 1 and labels[0][0] == t:
                    self.assertEqual(replay.locations(*args)[(x, y)][0]["lon"], 148.2)
                else:
                    with self.assertRaises(ValueError):
                        replay.locations(*args)

    def test_incomplete_data_and_substitution(self):
        for ids in ([1, 1], [True], []):
            with self.assertRaises(ValueError):
                archive.members(dict(objectIdFieldName="OBJECTID", objectIds=ids))
        with self.assertRaises(ValueError):
            archive.validate(
                dict(type="FeatureCollection", exceededTransferLimit=True), "vic", [1]
            )
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "index.json").write_text("{}")
            with self.assertRaisesRegex(ValueError, "Source changed"):
                list(archive.records(root))
            (root / "nsw.json.source").write_text(json.dumps(dict(url="other")))
            with self.assertRaisesRegex(ValueError, "request changed"):
                archive.fetch(root, "nsw", "nsw.json", "expected")

    @unittest.skipUnless(
        os.getenv("GA_BUSHFIRE_ARCHIVE"), "Requires pinned opened archive"
    )
    def test_reproduce_paired_totals_from_original_points(self):
        root = Path(os.environ["GA_BUSHFIRE_ARCHIVE"])
        inventory = study.Inventory(archive.records(root / "source"))
        scenes = study.observations(root)
        counts = study.annotate(scenes, inventory)
        stats, events = study.summarize(scenes, inventory, counts)
        manifest = study.verified_json(
            root / "assessment.json",
            "849565462d0c47f0214dcbbedce79af5d5836361778774975e476ff686ad012e",
        )
        self.assertEqual(
            (stats, events, scenes),
            (manifest["summary"], manifest["events"], manifest["scenes"]),
        )
        self.assertEqual(
            (stats["within_dates"]["ids"], stats["open_end"]["ids"]), (14, 4)
        )
        self.assertEqual((counts["two"], counts["three"]), (64, 58))

"""No image or service access is needed to verify the perimeter loader."""

from collections import Counter
import contextlib
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from scripts import fire_h09_budget_states as states


class PerimeterSnapshot(unittest.TestCase):
    def setUp(self):
        cache = TemporaryDirectory()
        self.addCleanup(cache.cleanup)
        self.root = Path(cache.name)
        self.index = {}
        for state, (field, year) in states.SEASONS.items():
            self.write(
                state + ".json",
                states.ids_url(state),
                dict(objectIdFieldName="OBJECTID", objectIds=[12]),
            )
            name, url, _ = next(states.source.parts(state, [12]))
            props = dict.fromkeys(states.source.LAYERS[state][2].split(","))
            props.update(OBJECTID=12)
            props[field] = year
            rings = [
                [[0, 0], [4, 0], [4, 4], [0, 4], [0, 0]],
                [[1, 1], [1, 2], [2, 2], [2, 1], [1, 1]],
            ]
            self.write(
                name,
                url,
                dict(
                    type="FeatureCollection",
                    features=[
                        dict(
                            type="Feature",
                            properties=props,
                            geometry=dict(type="Polygon", coordinates=rings),
                        )
                    ],
                ),
            )
        states.publish(self.root / "index.json", self.index)
        self.pin = states.digest((self.root / "index.json").read_bytes())
        pinned = patch.object(states, "PIN", self.pin)
        pinned.start()
        self.addCleanup(pinned.stop)

    def write(self, name, url, data):
        raw = json.dumps(data).encode()
        (self.root / name).write_bytes(raw)
        self.index[name] = states.digest(raw)
        (self.root / (name + ".source")).write_text(
            json.dumps(dict(url=url, sha256=self.index[name]))
        )

    def test_resume_verifies_batches_without_network_and_preserves_holes(self):
        for state, where in [("nsw", "FireYear=202324"), ("vic", "SEASON=2024")]:
            params = parse_qs(urlsplit(states.ids_url(state)).query)
            self.assertEqual(params["where"], [where])
            self.assertEqual(params["geometry"], ["145.7,-40.2,152.6,-32.65"])
        (self.root / "index.json").unlink()
        with (
            patch.object(
                states.source,
                "urlopen",
                side_effect=AssertionError("Unexpected request"),
            ),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(states.collect(self.root), self.pin)
            self.assertEqual(states.collect(self.root), self.pin)
        rows = list(states.records(self.root))
        self.assertEqual([k for k, _ in rows], ["nsw", "vic"])
        self.assertEqual([len(f["geometry"]["coordinates"]) for _, f in rows], [2, 2])

    def test_no_partial_results_when_later_receipt_or_data_changes(self):
        key, url, _ = next(states.source.parts("vic", [12]))
        receipt = self.root / (key + ".source")
        original = receipt.read_bytes()
        receipt.write_text(json.dumps(dict(url=url + "x", sha256=self.index[key])))
        with self.assertRaisesRegex(ValueError, "receipt"):
            next(states.records(self.root))
        receipt.write_bytes(original)
        (self.root / key).write_text("{}")
        with self.assertRaisesRegex(ValueError, "Source changed"):
            next(states.records(self.root))

    def test_wrong_season_rejected_even_with_intact_receipt(self):
        key, url, ids = next(states.source.parts("vic", [12]))
        obj = json.loads((self.root / key).read_bytes())
        obj["features"][0]["properties"]["SEASON"] = 2020
        self.write(key, url, obj)
        with self.assertRaisesRegex(ValueError, "season"):
            states.read(self.root, "vic", key, url, self.index[key], ids)

    def test_missing_column_and_wrong_feature_membership(self):
        key, url, ids = next(states.source.parts("nsw", [12]))
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            states.read(self.root, "nsw", key, url, self.index[key], [12, 13])
        obj = json.loads((self.root / key).read_bytes())
        del obj["features"][0]["properties"]["StartDate"]
        self.write(key, url, obj)
        with self.assertRaisesRegex(ValueError, "schema"):
            states.read(self.root, "nsw", key, url, self.index[key], ids)


@unittest.skipUnless(
    os.getenv("GA_FIRE_H09_BUDGET_STATES"),
    "Needs the pinned public state perimeter snapshot",
)
class AgencyArchive(unittest.TestCase):
    def test_complete_public_archive(self):
        rows = list(states.records(Path(os.environ["GA_FIRE_H09_BUDGET_STATES"])))
        self.assertEqual(Counter(s for s, _ in rows), {"nsw": 214, "vic": 107})
        holes = Counter()
        for state, f in rows:
            geo = f["geometry"]
            polygons = (
                [geo["coordinates"]] if geo["type"] == "Polygon" else geo["coordinates"]
            )
            holes[state] += sum(len(poly) - 1 for poly in polygons)
        self.assertEqual(holes, {"nsw": 45, "vic": 43})

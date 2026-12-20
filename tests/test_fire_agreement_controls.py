"""Checks for the offline agreement control sample, with optional archive verification."""

from collections import Counter
from importlib.util import find_spec
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless

READY = all(find_spec(x) for x in ("cv2", "numpy"))
if READY:
    from scripts import fire_agreement_controls as controls

A = [0.1, 0.2, 0.3, 0.4]
B = [0.4, 0.5, 0.6, 0.7]


def frame(**changes):
    old = dict(
        key="a",
        group="tower",
        part="clear",
        stamp=1,
        score=0.2,
        aux=0.2,
        alarm=False,
        base=None,
    )
    old.update(changes)
    return old


@skipUnless(READY, "Requires camera diagnostics environment")
class ControlTests(TestCase):
    def setUp(self):
        self.forecast = dict(key="a", boxes=[[0.5, A], [0.4, B]])

    def test_expert_threshold_location_and_order(self):
        self.assertEqual(controls.expert(self.forecast["boxes"]), A)
        self.assertIsNone(controls.expert([]))
        self.assertIsNone(controls.expert([[0.499, A]]))
        for boxes in (
            [[0.7, A], [0.8, B]],
            [[0.8, [0.1, 0.2, 0.1, 0.3]]],
            [[float("nan"), A]],
        ):
            with self.assertRaises(ValueError):
                controls.expert(boxes)

    def test_review_cannot_substitute_for_primary_or_expert(self):
        row = controls.camera_row(frame(base=B), self.forecast, {}, None)
        self.assertEqual(row["base"], B)
        self.assertEqual(row["expert"], A)
        self.assertIsNone(row["pbox"])
        self.assertIsNone(row["sbox"])
        self.assertFalse(row["alarm"])
        self.assertIsNone(row["truth"])
        alarm = controls.camera_row(
            frame(score=0.5, alarm=True, base=B), self.forecast, {}, None
        )
        self.assertEqual(alarm["pbox"], B)
        self.assertTrue(alarm["alarm"])

    def test_proposals_need_the_same_bytes_and_scores(self):
        weak = {"a": [A, B]}
        row = controls.camera_row(frame(), self.forecast, weak, None)
        self.assertEqual((row["pbox"], row["sbox"]), (A, B))
        for old in (
            frame(key="b"),
            frame(score=0.1),
            frame(base=A),
            frame(aux=0.5),
            frame(alarm=True),
        ):
            with self.assertRaises(ValueError):
                controls.camera_row(old, self.forecast, weak, None)
        for restored, box in ((0.49, B), (0.5, None)):
            with self.assertRaises(ValueError):
                controls.camera_row(
                    frame(aux=0.5, restored=restored, aux_box=box),
                    self.forecast,
                    {},
                    None,
                )

    def test_photo_cannot_escape_or_change(self):
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve() / "input"
            root.mkdir()
            path = root / "frame"
            path.write_bytes(b"image")
            (root / "link").symlink_to(path)
            (root.parent / "outside").write_bytes(b"image")
            key = controls.fingerprint(b"image")
            self.assertEqual(controls.photo(root, "frame", key), path)
            path.write_bytes(b"other")
            for name in ("link", "../outside", "frame"):
                with self.assertRaises(ValueError):
                    controls.photo(root, name, key)

    def test_packet_bound_to_plan_and_bytes(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)

            def packet(file, data):
                blob = controls.serialize(data)
                (root / file).write_bytes(blob)
                return controls.fingerprint(blob)

            plan = packet("plan.json", {"part": "clear"})
            for expected in (plan, "wrong"):
                block = packet("0000.json", dict(plan=expected, rows=[self.forecast]))
                pin = packet("index.json", dict(plan=plan, blocks=[block]))
                if expected == plan:
                    self.assertEqual(controls.blocks(root, pin)[1], [self.forecast])
                    packet("0000.json", dict(plan=plan, rows=[]))
                with self.assertRaises(ValueError):
                    controls.blocks(root, pin)

    @skipUnless(
        os.environ.get("GA_AGREEMENT_CONTROLS_ARCHIVE"),
        "Optional previously opened archive",
    )
    def test_open_controls_and_independent_source_labels(self):
        rows = controls.load(os.environ["GA_AGREEMENT_CONTROLS_ARCHIVE"])
        self.assertEqual(len(rows), 12028)
        camera = [r for r in rows if not r["part"].startswith("fr-")]
        self.assertEqual(Counter(r["part"] for r in camera), controls.COUNTS)
        self.assertTrue(all(r["truth"] is None for r in camera))
        self.assertTrue(
            all(
                (
                    r["path"] is None
                    if r["part"] == "reserved"
                    else r["path"].is_absolute()
                )
                for r in rows
            )
        )
        singles = [r for r in rows if r["part"].startswith("fr-")]
        self.assertEqual(
            Counter(r["part"] for r in singles if r["truth"] == []),
            {"fr-hard": 681, "fr-matched": 8, "fr-extended": 23},
        )
        self.assertEqual(
            Counter(r["part"] for r in singles if r["truth"] is None), {"fr-video": 12}
        )
        self.assertEqual(sum(bool(r["truth"]) for r in singles), 506)

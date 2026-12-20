"""Access only synthetic inputs unless the previously exposed data are explicitly enabled."""

import hashlib
from importlib.util import find_spec
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

READY = all(find_spec(k) for k in ("cv2", "numpy"))
if READY:
    from scripts import fire_smoke_agreement as ag

LEFT = [0.05, 0.05, 0.25, 0.25]
RIGHT = [0.65, 0.65, 0.85, 0.85]


def row(**values):
    base = dict(
        part="clear",
        key="a",
        group="one",
        stamp=0,
        base=None,
        alarm=False,
        primary=0.2,
        pbox=LEFT,
        secondary=0.1,
        sbox=RIGHT,
        expert=LEFT,
        truth=None,
    )
    base.update(values)
    return base


def decided(**values):
    sample = row(**values)
    return dict(sample, outputs=ag.choose(sample))


@unittest.skipUnless(READY, "Smoke analysis environment")
class Agreement(unittest.TestCase):
    def test_weak_confidence_must_come_from_the_matching_box(self):
        self.assertEqual(ag.choose(row())["same_area"], LEFT)
        split = ag.choose(row(pbox=RIGHT, sbox=LEFT, secondary=0.49))
        self.assertIsNone(split["same_area"])
        self.assertEqual(split["score"], LEFT)
        self.assertEqual(
            ag.choose(row(pbox=RIGHT, sbox=LEFT, secondary=0.5))["same_area"], LEFT
        )
        self.assertIsNone(ag.choose(row(primary=0.19, secondary=None))["score"])
        self.assertIsNone(ag.choose(row(pbox=[0.05, 0.05, 0.09, 0.25]))["same_area"])
        for invalid in (None, [0, 0, 0.5, 0.5], [0, 0, 1, 0], [False, 0.1, 0.3, 0.5]):
            self.assertIsNone(ag.choose(row(expert=invalid, pbox=invalid))["same_area"])
        with self.assertRaises(ValueError):
            ag.choose(row(primary=float("nan")))

    def test_existing_alarm_and_review_survive_other_location(self):
        for alarm in (True, False):
            sample = row(alarm=alarm, base=RIGHT)
            self.assertEqual(ag.choose(sample), dict.fromkeys(ag.ARMS, RIGHT))
            self.assertFalse(ag.targets([sample]))
        with self.assertRaises(ValueError):
            ag.choose(row(alarm=True))

    def test_workload_never_uses_camera_days_or_merges_different_sites(self):
        items = [
            decided(base=LEFT),
            decided(stamp=300),
            decided(stamp=601),
            decided(part="watch"),
            decided(group="two", pbox=RIGHT),
        ]
        result = ag.workload(items)
        self.assertEqual(result["original_episodes"], 1)
        self.assertEqual(result["same_area_episodes"], 3)
        self.assertEqual(result["same_area_added"], 2)
        self.assertEqual(result["score_added"], 3)
        self.assertNotIn("false_alarms", result)
        result = ag.singles(
            [
                decided(truth=[]),
                decided(),
                decided(truth=[RIGHT]),
                decided(truth=[LEFT]),
            ]
        )
        self.assertEqual(result["smoke"]["same_area_matched"], 1)
        self.assertEqual(result["smoke"]["same_area"], 2)
        self.assertEqual(result["unknown"]["frames"], 1)
        self.assertEqual(result["negative"]["frames"], 1)

    def test_pre_onset_response_is_not_a_hit(self):
        def point(t, **changes):
            r = decided(**changes)
            return dict(
                offset=t,
                marks=[] if t < 0 else [LEFT],
                decisions={
                    k: dict(box=b, response=bool(b)) for k, b in r["outputs"].items()
                },
            )

        views = [dict(points=[point(-1), point(0), point(16, base=LEFT)])]
        comparison = ag.french_summary(views)
        self.assertEqual(comparison["original"]["no_prior"], 1)
        self.assertEqual(comparison["same_area"]["no_prior"], 0)
        self.assertEqual(comparison["same_area"]["seconds_saved"], [16])

    def test_resumed_boxes_are_bound_to_image_model_and_archived_score(self):
        for output in (0.2, 0.20000001):
            with self.subTest(output=output), TemporaryDirectory() as temp:
                root = Path(temp)
                photo = root / "one"
                photo.write_bytes(b"test photo")
                key = hashlib.sha256(photo.read_bytes()).hexdigest()
                one = row(key=key, pbox=None, path=photo)
                folder = root / "out"
                detector = SimpleNamespace(primary=lambda data: (output, LEFT))
                with (
                    patch.dict(
                        os.environ,
                        GA_SMOKE_PRIMARY_ONNX="a",
                        GA_SMOKE_SECONDARY_ONNX="b",
                    ),
                    patch.object(ag.bench, "SmokeDetector", return_value=detector),
                    patch.object(ag.bench, "_decode", side_effect=lambda x: x),
                ):
                    batch = [one.copy()]
                    first = ag.recover(batch, folder)
                    self.assertEqual(
                        ag.choose(batch[0])["same_area"],
                        LEFT if output == 0.2 else None,
                    )
                    self.assertEqual(len(first["rejected"]), int(output != 0.2))
                    photo.write_bytes(b"wrong photo")
                    with self.assertRaises(ValueError):
                        ag.recover([one.copy()], root / "unverified")
                self.assertEqual(first, ag.recover([one.copy()], folder))
                file = folder / "0000.json"
                packet = json.loads(file.read_bytes())
                packet["record"]["box"] = RIGHT
                file.write_text(json.dumps(packet))
                with self.assertRaises(ValueError):
                    ag.recover([one.copy()], folder)
                with self.assertRaises(ValueError):
                    ag.recover([dict(one, primary=0.3)], folder)

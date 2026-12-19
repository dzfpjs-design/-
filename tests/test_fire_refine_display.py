"""The refinement arm may neither create a field alert nor change existing work."""

from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

try:
    import cv2
    import numpy as np
    from scripts.fire_refine_assess import (
        combine,
        compare,
        METHODS,
        validate,
        exchanges,
        supplement,
    )
    from scripts.fire_refine_evidence import conditions, picture
    from scripts.fire_refine_fit import MODES
except ModuleNotFoundError as exc:
    if exc.name not in {"torch", "numpy", "PIL", "cv2"}:
        raise
    raise unittest.SkipTest("requires the local camera model runtime") from exc


ORIG = [0.45, 0.45, 0.48, 0.48]
FIX = [0.48, 0.47, 0.52, 0.50]
OTHER = [0.7, 0.6, 0.71, 0.62]
FREE = dict(good=True, alarm=False, follow=False, cue=None)


def show(peak=0.9, box=FIX, second=0.96, **change):
    preds = [
        dict(source=peak, score=0.1, original=ORIG, box=box),
        dict(source=0.02, score=second, original=FIX, box=OTHER),
    ]
    return combine(
        {**FREE, **change}, dict.fromkeys(MODES, preds), 0.5, dict.fromkeys(MODES, 0.8)
    )


class Display(unittest.TestCase):
    def test_no_replacement_when_additional_detector_prefers_another_location(self):
        for peak, expected in ((0.7, ORIG), (0.25, OTHER)):
            row = show(peak=peak)
            case = dict(row, current=None, alarm=False, follow=False)
            supplement(case)
            self.assertEqual(case["native_fill"]["total"], expected)
            self.assertEqual(case["native_fill"]["extra"], expected)
        for block in ("alarm", "follow"):
            record = dict(show(peak=0.25), current=None, alarm=False, follow=False)
            record[block] = True
            supplement(record)
            self.assertIsNone(record["monitor_fill"]["extra"])

    def test_unchanged_event_count_can_hide_an_exchange(self):
        def observed(event, reference, lag):
            return dict(**show(), boxes=[reference], event=event, lag=lag)

        a, b, c = (
            observed("first", ORIG, 60),
            observed("second", OTHER, 0),
            observed("first", OTHER, 61),
        )
        result = exchanges([a, b, c])["native_order"]
        self.assertEqual(
            result,
            dict(
                gained=2, lost=1, kept=0, gained_events=1, lost_events=1, kept_events=0
            ),
        )

    def test_existing_alerts_followups_unchanged(self):
        for row in (
            show(alarm=True),
            show(follow=True),
            show(good=False),
            show(alarm=True, cue=FIX),
            show(cue=OTHER),
        ):
            self.assertTrue(all(not row[m]["extra"] for m in METHODS))
        self.assertTrue(
            all(v["total"] == FIX for v in show(alarm=True, cue=FIX).values())
        )

    def test_workload_and_fusion_have_distinct_denominators(self):
        row = show(peak=0.50001)
        self.assertIsNone(row["history"]["extra"])
        self.assertIsNone(row["native_order"]["total"])
        self.assertEqual(row["native_joint"]["total"], OTHER)
        active = show(second=0.7)
        self.assertEqual(active["monitor_fixed"]["extra"], FIX)
        self.assertEqual(active["monitor_order"]["extra"], OTHER)
        self.assertIsNone(active["monitor_joint"]["extra"])
        self.assertEqual(show(box=[0.0, 0.0, 0.8, 0.6])["native_fixed"]["total"], ORIG)
        diff = compare({"days": [active]}, {"days": [row]})
        self.assertEqual(diff["monitor_joint"]["swaps"], 1)

    def test_missing_inputs_and_wrong_peak_identity(self):
        row = combine(FREE, dict.fromkeys(MODES, []), 0.4, dict.fromkeys(MODES, 0.3))
        self.assertTrue(all(not v["ready"] and not v["total"] for v in row.values()))
        candidate = dict(source=0.2, original=ORIG, box=FIX, score=0.8)
        peak = dict(peaks=[dict(box=ORIG, score=0.2)])
        validate(peak, [candidate])
        for change in [
            dict(source=0.1),
            dict(score=float("nan")),
            dict(original=OTHER),
            dict(box=[0.1, 0.5, 0.2, 0.3]),
        ]:
            with self.assertRaises(ValueError):
                validate(peak, [{**candidate, **change}])


class Evidence(unittest.TestCase):
    def test_station_time_and_image_lock(self):
        src = dict(group="west", stamp=300, digest="test")
        air = dict(wind_m_s=7.3, humidity_pct=16.7, wind_age=5, humidity_age=20)

        def at(**change):
            return conditions(src, dict(src, weather={**air, **change}))

        self.assertEqual(at(), air)
        self.assertIsNone(conditions(src, None))
        self.assertIsNone(conditions(src, dict(src, weather=None)))
        for key, value in [("stamp", 301), ("digest", "other"), ("group", "east")]:
            with self.assertRaises(ValueError):
                conditions(src, {**src, key: value, "weather": air})
        for change in [
            dict(wind_age=6),
            dict(humidity_age=21),
            dict(wind_age=-1),
            dict(humidity_pct=101),
        ]:
            with self.assertRaises(ValueError):
                at(**change)

    def test_lossless_color_and_reject_swapped_picture(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            data = np.zeros((14, 25, 3), dtype=np.uint8)
            data[0, :, 0] = 170
            data[-1, :, 2] = 245
            (root / "clip.rgb").write_bytes(data.tobytes())
            item = dict(
                packet="clip", size=[25, 14], rgb=sha256(data.tobytes()).hexdigest()
            )
            name, sha = picture(root, (root, item))
            self.assertEqual(picture(root, (root, item)), (name, sha))
            restored = cv2.imread(str(root / name))
            np.testing.assert_array_equal(restored[:, :, ::-1], data)
            (root / name).write_bytes(b"damaged")
            with self.assertRaises(ValueError):
                picture(root, (root, item))
            self.assertEqual((root / name).read_bytes(), b"damaged")

    def test_rebuild_after_cache_removal_requires_exact_pixels(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / "clip.rgb"
            data = np.arange(60, dtype=np.uint8).reshape(4, 5, 3)
            path.write_bytes(data.tobytes())
            item = dict(
                packet="clip", size=[5, 4], rgb=sha256(data.tobytes()).hexdigest()
            )
            name, pin = picture(root, (root, item))
            path.write_bytes(b"corrupt")
            with self.assertRaises(ValueError):
                picture(root, (root, item))
            path.unlink()
            self.assertEqual(picture(root, (root, item)), (name, pin))
            with self.assertRaises(ValueError):
                picture(root, (root, dict(item, size=[4, 5])))
            self.assertTrue(cv2.imwrite(str(root / name), data))
            with self.assertRaises(ValueError):
                picture(root, (root, item))
            (root / name).unlink()
            with self.assertRaises(ValueError):
                picture(root, (root, item))

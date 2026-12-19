"""Read-only camera profile and paired UAV archive checks. No inference or network."""
from collections import Counter
from importlib.util import find_spec
from io import BytesIO
import json
import os
from pathlib import Path
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile, ZIP_DEFLATED

from PIL import Image

VISION = all(find_spec(name) is not None for name in ("numpy", "cv2"))
ARCHIVE = os.environ.get("GA_FIRE_SIZE_CHECK")
if VISION:
    import numpy as np
    from scripts import fire_flame_pairs as flame
    from scripts import fire_sensor_audit as audit
    from scripts.fire_sensor_replay import Offset, SHIFTS
    from scripts.fire_sensor_size import PROFILES, checked, render


def flags(alarm, located):
    return dict(alarm=alarm, located=located, cue=located, correct=alarm and located,
                weak=located and not alarm, bytes=10)


@unittest.skipUnless(VISION, "requires numpy and OpenCV")
class SensorSizeTests(unittest.TestCase):
    def test_thumbnails_keep_source_aspect_and_do_not_upscale(self):
        for source, expected in [
            ((320, 192), [(320, 192)] * 3),
            ((1920, 1080), [(1280, 720), (1280, 720), (1024, 576)]),
            ((2048, 1536), [(960, 720), (1280, 960), (1024, 768)]),
        ]:
            image = Image.new("RGB", source)
            pictures = [render(image, bounds) for bounds in PROFILES.values()]
            self.assertEqual([size for size, _ in pictures], expected)
            for size, raw in pictures:
                with Image.open(BytesIO(raw), formats=("JPEG",)) as actual:
                    actual.load()
                    self.assertEqual(actual.size, size)
            self.assertEqual(image.size, source)
            if source == (1920, 1080):
                self.assertEqual(pictures[0], pictures[1])

    def test_shift_moves_only_inside_padding_then_restores_y(self):
        image = np.full((1, 3, 64, 32), 114 / 255, np.float32)
        image[:, :, 16:48] = 1
        before = image.copy()
        for delta in SHIFTS:
            session = Mock()
            raw = np.array([[[8], [32 + delta], [4], [5], [.75]]], np.float32)
            session.run.return_value = [raw]
            result, = Offset(session, delta).run(None, {"input": image})
            shifted = session.run.call_args.args[1]["input"]
            expected = np.full_like(image, 114 / 255)
            expected[:, :, 16 + delta:48 + delta] = 1
            np.testing.assert_array_equal(shifted, expected)
            np.testing.assert_array_equal(result.ravel(), [8, 32, 4, 5, .75])
            self.assertEqual(raw[0, 1, 0], 32 + delta)
            np.testing.assert_array_equal(image, before)

    def test_reject_wraparound_and_non_protocol_shifts_before_inference(self):
        session = Mock()
        for row, delta in [(0, -4), (-1, 4), (None, 0), (None, 3)]:
            image = np.full((1, 3, 64, 32), 114 / 255, np.float32)
            if row is not None:
                image[0, 1, row, 0] = 0
            with self.assertRaises(ValueError):
                Offset(session, delta).run(None, {"input": image})
        session.run.assert_not_called()

    def test_equal_totals_can_hide_lost_frames_and_groups(self):
        miss, weak, hit = flags(False, False), flags(False, True), flags(True, True)
        rows = [dict(group=g, normal=n, primary=p) for g, n, p in (
            ("a", hit, miss), ("a", miss, hit), ("b", weak, miss), ("c", miss, weak),
        )]
        counts = audit.count(rows, "primary")
        self.assertEqual(counts["located"], [2, 2])
        for key in ("new", "lost"):
            self.assertEqual(counts[key + "_frames"], 2)
            self.assertEqual(counts[key + "_groups"], 1)
            self.assertEqual(counts[key + "_alarm"], 1)

    def test_best_alignment_is_not_a_stable_hit(self):
        miss, hit = flags(False, False), flags(True, True)
        for first, rest in ((miss, hit), (hit, miss), (hit, hit)):
            result = audit.change([first] + [rest] * len(SHIFTS))
            self.assertEqual(result["correct"], dict(original=first["correct"], any=True,
                                                     all=first == rest, unstable=first != rest))
        with self.assertRaises(ValueError):
            audit.change([hit] * len(SHIFTS))

    def test_reject_modified_labels_wrong_zip_member_and_wrong_checksum(self):
        with self.assertRaises(ValueError):
            flame.samples(b"1 53451 NN")
        archive = BytesIO()
        name = "RGB.jpg"
        with ZipFile(archive, "w", ZIP_DEFLATED) as stream:
            stream.writestr(name, b"frame")
            info = stream.getinfo(name)
        data = archive.getvalue()
        entry = (0, name, info.compress_size, info.file_size, info.CRC)
        self.assertEqual(flame.unpack(data, entry), b"frame")
        for bad in [(0, "Thermal.jpg", *entry[2:]), (*entry[:-1], info.CRC ^ 1)]:
            with self.assertRaises(ValueError):
                flame.unpack(data, bad)

    @unittest.skipUnless(ARCHIVE, "set GA_FIRE_SIZE_CHECK to the frozen archive")
    def test_recompute_without_replacing_the_frozen_report(self):
        folder = Path(ARCHIVE)
        pin = "3b8dfab566c32889bce665d8f0cfa2fc5e509d0d7a6676b176abc7484eb3a775"
        frozen = json.loads(checked(folder / "result.json", pin))
        with patch.object(audit, "seal", side_effect=lambda path, data: data):
            self.assertEqual(audit.report(folder.parent, folder), frozen)
        self.assertEqual(len(frozen["cases"]), 1124)
        for mode in PROFILES:
            self.assertEqual(frozen["totals"]["early"][mode]["alarm"][0], 0)
            self.assertEqual(frozen["totals"]["inclusive"][mode]["correct"][0], 0)

    @unittest.skipUnless(ARCHIVE, "set GA_FIRE_SIZE_CHECK to the frozen archive")
    def test_paired_frames_match_labels_excluding_the_overlap(self):
        folder = Path(ARCHIVE) / "FLAME2"
        pin = "85965b9d7f864c7902f21e9bb03f7408fd8304ccd06bfa90f0f80e718fda6128"
        pairs = json.loads(checked(folder / "pairs.json", pin))
        plan = json.loads(checked(folder / "plan.json", pairs["protocol"]))
        windows = flame.samples(checked(folder / "labels.txt", flame.MARKS))
        self.assertEqual({str(k): v for k, v in windows.items()}, plan["windows"])
        self.assertEqual(set(pairs["groups"]), set(plan["windows"]))
        self.assertEqual(windows[13697], ["NN"] * 4 + ["YY"] * 4)
        frames = {k + j: v for k, labels in windows.items() for j, v in enumerate(labels)}
        self.assertNotIn(41642, frames)
        self.assertEqual(Counter(frames.values()), {"NN": 132, "YY": 76, "YN": 72})
        for key, pins in pairs["groups"].items():
            self.assertEqual(set(pins), set(flame.CHANNELS))
            for channel, hashes in pins.items():
                self.assertEqual(len(hashes), 8)
                for j, sha in enumerate(hashes):
                    checked(folder / channel / f"{int(key) + j}.jpg", sha)

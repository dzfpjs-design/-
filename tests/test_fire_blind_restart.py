"""Window pairing, time discontinuities and cold camera resets."""

from collections import Counter
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase

from scripts import fire_blind_restart as restart
from scripts.fire_blind_infer import Sequence
from scripts.fire_projectx_alignment import paired
from tests.test_fire_blind_compare import LEFT, RIGHT, marked, prediction


class ColdStart(TestCase):
    def setUp(self):
        times = (0, 45.01, 85, 105.01, 105.02)
        self.rows = [prediction(t) for t in times]
        self.sequence = Sequence(
            "a" * 32,
            times,
            tuple(r["sha256"] for r in self.rows),
            Path("unused"),
            tuple(map(str, times)),
        )

    def test_preserve_unknown_and_exact_minute_but_not_6001(self):
        label = marked(self.rows, {45.01: [LEFT], 105.01: [RIGHT]})
        clip, partial = restart.cut(self.sequence, label)
        self.assertEqual(clip.epochs, (45.01, 85, 105.01))
        self.assertEqual(partial["frames"][85][0], "unknown")
        self.assertEqual(clip.hashes, self.sequence.hashes[1:4])
        self.assertEqual(clip.files, self.sequence.files[1:4])
        self.assertIsNone(clip.video)
        control, _ = restart.cut(self.sequence, {**label, "kind": "interference"})
        self.assertEqual(control.epochs, (85, 105.01, 105.02))
        object.__setattr__(self.sequence, "video", object())
        with self.assertRaises(ValueError):
            restart.cut(self.sequence, label)

    def test_no_cherry_picking_or_carryover(self):
        reference = [prediction(0), prediction(60, pair=0, special=LEFT)]
        label = marked(reference[1:], {60: [LEFT]})
        reset = [prediction(60)]
        cold = {"x": reset}
        warm = {"x": reference}
        labels = {"x": label}
        rows = restart.matched(warm, cold, labels)
        out = restart.summary(rows, "smoke")["arms"]["smokeynet"]
        self.assertEqual(out["available"], dict(warm=1, cold=0, lost=1, gained=0))
        self.assertEqual(out["iou50"]["lost"], 1)
        for change in (
            dict(epoch=60.01),
            dict(sha256="d" * 64),
            dict(yolo11n={"response": True, "box": RIGHT}),
            dict(smokeynet=reference[-1]["smokeynet"]),
        ):
            altered = deepcopy(cold)
            altered["x"][0].update(change)
            with self.assertRaises(ValueError):
                restart.matched(warm, altered, labels)

    def test_alignment_uses_identical_minute_history_and_keeps_failure(self):
        clip = SimpleNamespace(
            epochs=(0, 48, 60, 120, 192.01), hashes=("a", "b", "a", "d", "e"), start=201
        )
        images = [SimpleNamespace(shape=(320, 480)) for _ in clip.epochs]
        counts = Counter()
        out = paired(clip, images, lambda *_: (None, "background"), counts)
        self.assertEqual(out[1], [202, 201, 48, "background"])
        self.assertEqual(out[2], [203, None, None, "no_pair"])
        self.assertEqual(out[3], [204, 203, 60, "background"])
        self.assertEqual(out[-1], [205, None, None, "no_pair"])
        self.assertEqual(counts, dict(warmup=1, background=2, no_pair=2))

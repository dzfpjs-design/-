"""FLAME 2 replay keeps rendered thermal cues distinct from RGB model output."""
from importlib.util import find_spec
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

READY = all(find_spec(name) for name in ("numpy", "cv2", "onnxruntime", "PIL"))
if READY:
    import numpy as np
    from scripts import fire_flame_audit as audit

INDEX = "afa8a7f4fb2f121ebc76556c649f16e51f2a731ad9f5150df0acabb5d2fd7747"


@unittest.skipUnless(READY, "Requires offline smoke dependencies")
class FlameAuditTest(unittest.TestCase):
    def test_palette_regions_reject_noise_and_uniform_scenes(self):
        image = np.full((254, 254, 3), 100, np.uint8)
        self.assertEqual(audit.bright_regions(image), 0)
        image[40, 40] = 255
        image[60:64, 60:64] = 160
        image[120:125, 120:125] = 0
        self.assertEqual(audit.bright_regions(image), 0)
        image[150:152, 150:152] = 255
        self.assertEqual(audit.bright_regions(image), 1)
        image[180:182, 180:182] = 230
        self.assertEqual(audit.bright_regions(image), 2)
        with self.assertRaises(ValueError):
            audit.bright_regions(image[:, :, 0])

    def test_heat_does_not_create_or_double_count_alarm_or_weak_cue(self):
        def row(p, s, bright):
            return dict(bright=bright, rgb=dict(primary=p, secondary=s, alarm=p >= .5,
                        weak=p < .5 and (p >= .2 or s >= .5), cue=None))

        rows = [row(.5, .6, 20), row(.2, .1, 10), row(.1, .5, 2), row(0., 0., 4), row(0., 0., 0)]
        self.assertEqual(audit.counts(rows), dict(frames=5, alarm=1, weak=2, secondary=2, cue=0,
                                                 bright=4, bright_only=1, review_union=4))
        rows[-2]["rgb"]["alarm"] = True
        with self.assertRaises(ValueError):
            audit.counts(rows)

    def test_incomplete_or_reordered_block_rejected(self):
        source = dict(frame=10030, label="NN", bright=3)
        block = dict(method="fixed", items=[dict(source=source, rgb={})])
        self.assertEqual(len(list(audit.rows_for([(source, None)], block, "fixed"))), 1)
        with self.assertRaises(ValueError):
            list(audit.rows_for([(source, None)], block, "different"))
        with self.assertRaises(ValueError):
            list(audit.rows_for([(dict(source, frame=10031), None)], block, "fixed"))
        with self.assertRaises(ValueError):
            list(audit.rows_for([(source, None), (source, None)], block, "fixed"))
        with self.assertRaises(ValueError):
            audit.summarize([source])

    def test_unsealed_index_and_archive_rejected(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            for name in ("index.json", "pairs.json"):
                (root / name).write_bytes(b"{}")
            with self.assertRaises(ValueError):
                audit.verify(root, root, INDEX)
            with self.assertRaises(ValueError):
                list(audit.archive(root))

    @unittest.skipUnless(os.getenv("GA_FIRE_SIZE_CHECK"), "Requires local FLAME 2 subset and frozen scores")
    def test_local_source_and_all_280_sealed_scores(self):
        root = Path(os.environ["GA_FIRE_SIZE_CHECK"]) / "FLAME2"
        report = audit.verify(root, root / "audit", INDEX)
        self.assertEqual((report["burns"], report["windows"], report["total"]["frames"]), (1, 35, 280))
        self.assertEqual(report["duplicates"]["pixels"], dict(RGB=0, Thermal=1, pairs=0, cross=0))
        for label, expected in (("NN", (6, 10, 116)), ("YN", (36, 28, 8)), ("YY", (71, 5, 0))):
            stats = report["labels"][label]
            self.assertEqual((stats["alarm"], stats["weak"], stats["bright_only"]), expected)
            self.assertEqual(stats["bright"], stats["frames"])


if __name__ == "__main__":
    unittest.main()

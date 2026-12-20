"""Synthetic image references, no model weight, site, archive, or network dependency."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from scripts.fire_blind_infer import Sequence, freeze
from scripts.fire_restart_consensus import decide, infer, subset, verified

A = [0.1, 0.1, 0.3, 0.3]
B = [0.5, 0.5, 0.75, 0.75]


class CameraAgreement(TestCase):
    def test_preserve_existing_detection(self):
        self.assertEqual(
            decide([[0.5, A]], []), dict(base81=[0.5, A], agreement=[0.5, A])
        )
        self.assertEqual(
            decide([[0.6, A], [0.4, B]], [[0.9, B]])["agreement"], [0.6, A]
        )

    def test_secondary_model_alone_or_distant_is_not_corroboration(self):
        for a, b in [
            ([], [[0.8, A]]),
            ([[0.3, A]], [[0.9, B]]),
            ([[0.1999, A]], [[0.9, A]]),
            ([[0.45, A]], [[0.1999, A]]),
            ([[0.21, [0, 0, 0.5, 0.3]]], [[0.7, [0, 0, 0.5, 0.3]]]),
        ]:
            self.assertEqual(decide(a, b), dict(base81=None, agreement=None))

    def test_exact_threshold_maximum_weakest_member_and_weighted_position(self):
        a = [0, 0, 0.25, 0.25]
        b = [0, 0, 0.5, 0.25]
        matched = decide([[0.2, a]], [[0.4, b]])
        self.assertIsNone(matched["base81"])
        score, box = matched["agreement"]
        self.assertEqual(score, 0.2)
        self.assertAlmostEqual(box[2], 5 / 12)
        self.assertAlmostEqual(box[3], 0.25)
        agreement = decide([[0.49, A], [0.42, B]], [[0.79, B], [0.26, A]])["agreement"]
        self.assertEqual(agreement[0], 0.42)
        for left, right in zip(agreement[1], B, strict=True):
            self.assertAlmostEqual(left, right)

    def test_refuse_broken_model_output(self):
        for rows in (
            [[float("nan"), A]],
            [[0.5, [0, 0.7, 1, 0.4]]],
            [[0.1, B], [0.5, A]],
        ):
            with self.assertRaises(ValueError):
                decide(rows, [])

    def test_exact_subsequence_without_replacement(self):
        seq = Sequence("a", (0, 1, 2), ("p", "q", "r"), Path("root"), ("x", "y", "z"))
        key = dict(id="a", epochs=[1, 2], sha256=["q", "r"])
        self.assertEqual(
            subset([seq], [key]), {"q": (Path("root"), "y"), "r": (Path("root"), "z")}
        )
        for change in (dict(epochs=[0, 1]), dict(sha256=["r", "q"])):
            with self.assertRaises(ValueError):
                subset([seq], [{**key, **change}])

    def test_checkpoints_bind_source_and_policy(self):
        with TemporaryDirectory() as work:
            folder = Path(work)
            path = folder / "part-000.json"
            rows = {"a": {"raccoon": [], "quokka": []}}
            digest = freeze(path, dict(plan="ok", rows=rows))
            freeze(path.with_suffix(".sha256"), digest)
            self.assertEqual(verified(path, digest)["rows"], rows)

            def restore(key="a", plan="ok"):
                return infer(folder, None, {key: None}, plan, 1)

            self.assertEqual(restore(), rows)
            with self.assertRaises(ValueError):
                restore("b")
            with self.assertRaises(ValueError):
                restore(plan="changed")
            path.write_bytes(b"{}")
            with self.assertRaises(ValueError):
                restore()

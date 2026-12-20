"""Synthetic three-way localization tests with no model engine or source images."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scripts import fire_still_triple as triple
from scripts.fire_blind_infer import freeze

A = [0, 0, 0.25, 0.25]
B = [0.5, 0.5, 0.75, 0.75]


def head(box=A, prompt=True):
    return {"box": box, "prompt": prompt, "logit": 1}


class Triple(TestCase):
    def test_strong81_has_no_exception(self):
        self.assertIsNone(triple.strict(head(), [[0.95, A]], []))
        self.assertIsNone(triple.strict(head(), [[0.95, A]], [[0.99, B]]))
        self.assertIsNone(triple.strict(head(prompt=False), [[0.95, A]], [[0.99, A]]))
        self.assertIsNone(triple.strict(head(B), [[0.95, A]], [[0.90, A]]))
        self.assertEqual(triple.strict(head(), [[0.95, A]], [[0.90, A]]), A)

    def test_pair_cutoffs_and_area(self):
        self.assertEqual(triple.strict(head(), [[0.2, A]], [[0.2, A]]), A)
        self.assertIsNone(triple.strict(head(), [[0.19999, A]], [[0.2, A]]))
        self.assertIsNone(triple.strict(head(), [[0.2, A]], [[0.19999, A]]))
        self.assertEqual(
            triple.strict(head(), [[0.5, A]], [[0.5, [0, 0, 0.5, 0.25]]]),
            [0, 0, 0.375, 0.25],
        )
        self.assertIsNone(
            triple.strict(head(), [[0.5, A]], [[0.5, [0, 0, 0.5001, 0.25]]])
        )
        large = [0, 0, 0.5, 0.3]
        self.assertIsNone(triple.strict(head(), [[0.9, large]], [[0.9, large]]))

    def test_localizer_cutoff_and_strict_types(self):
        boxes = [[0.5, A]]
        self.assertEqual(triple.strict(head([0, 0, 0.05, 0.25]), boxes, boxes), A)
        self.assertIsNone(triple.strict(head([0, 0, 0.0499, 0.25]), boxes, boxes))
        for invalid in (
            head(prompt=1),
            head([0.5, 0, 0.25, 0.5]),
            head([0, 0, float("nan"), 0.5]),
        ):
            with self.assertRaises(ValueError):
                triple.strict(invalid, boxes, boxes)

    def test_uses_all_proposals_but_no_cherry_pick_after_ranking(self):
        self.assertEqual(triple.strict(head(), [[0.91, B], [0.6, A]], [[0.90, A]]), A)
        self.assertIsNone(
            triple.strict(head(), [[0.91, B], [0.6, A]], [[0.85, B], [0.72, A]])
        )

    def test_manifest_binds_each_block_to_keys_and_threshold(self):
        with (
            TemporaryDirectory() as directory,
            patch.object(triple, "LENGTHS", {"reset": 1}),
        ):
            root = Path(directory)
            plan = freeze(
                root / "plan.json",
                dict(
                    block=1,
                    acceptance=False,
                    field_evidence=False,
                    history=False,
                    folds={"reset": ["x"]},
                    threshold=0.2,
                ),
            )
            row = head()
            path = root / "reset-0000.json"
            pin = freeze(path, dict(rows={"x": row}, plan=plan))
            index = freeze(root / "reset.json", dict(plan=plan, blocks=[pin]))
            pins = {"plan": plan, "reset": index}
            self.assertEqual(triple.single(root, pins)[0], {"x": row})
            path.write_bytes(b"{}")
            with self.assertRaises(ValueError):
                triple.single(root, pins)
            for record in ({"y": row}, {"x": head(prompt=False)}):
                path.unlink()
                wrong = freeze(path, dict(rows=record, plan=plan))
                (root / "reset.json").unlink()
                pins["reset"] = freeze(
                    root / "reset.json", dict(plan=plan, blocks=[wrong])
                )
                with self.assertRaises(ValueError):
                    triple.single(root, pins)

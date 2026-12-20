"""Public training supplement invariants, with no access to project evaluation material."""

from hashlib import sha1
import unittest

from scripts import fire_sai_training as train


def record(name, digest, split="train"):
    return (f"data/{split}/images/{name}.jpg", "any", 112, digest*64)


def label(value=b""):
    return [sha1(b"blob " + str(len(value)).encode() + b"\0" + value).hexdigest(), len(value)]


class TrainingSubset(unittest.TestCase):
    def test_uses_train_numeric_and_excludes_duplicated_bytes(self):
        rows = [record("1", "a"), record("2", "a"), record("3", "b"), record("4", "b", "val"),
                record("Generated Image", "c"), record("٥", "c")]
        labels = {f"data/train/labels/{n}.txt": label() for n in (1, 2)}
        kept = train.candidates(rows, labels)
        self.assertEqual([r["image"] for r in kept], ["data/train/images/1.jpg"])

    def test_unverified_blank_not_allowed(self):
        with self.assertRaises(ValueError):
            train.candidates([record("1", "a")], {"data/train/labels/1.txt": ["0"*40, 0]})

    def test_conflicting_annotation_same_bytes_rejected(self):
        labels = {"data/train/labels/1.txt": label(), "data/train/labels/2.txt": label(b"content")}
        with self.assertRaises(ValueError):
            train.candidates([record("1", "a"), record("2", "a")], labels)

    def test_balanced_smallest_first_before_pixel_dedup(self):
        rows = [dict(digest="a", box=[0., 0., .1, .03]), dict(digest="b", box=[0., 0., .01, .01]),
                dict(digest="c", box=[0., 0., .5, .5]), dict(digest="e", box=None)]
        self.assertEqual([r["digest"] for r in train.choose(rows)], ["b", "e"])

    def test_excludes_both_sides_of_near_ambiguous_pair(self):
        import numpy as np

        values = []
        for name, p, brightness in [("a", True, 0), ("b", False, 4), ("c", True, 80),
                                    ("d", True, 82), ("e", False, 100)]:
            values.append((dict(digest=name, box=[0., 0., .05, .05] if p else None),
                           (name, 12, np.full((4, 4), brightness, dtype=np.float32))))
        kept, removed = train.distinct(values)
        self.assertEqual([r["digest"] for r in kept], ["c", "e"])
        self.assertEqual(removed, dict(ambiguous=2, repeated=1))

    def test_cap_guards_download_budget(self):
        rows = [dict(digest=str(i), box=[0., 0., .01, .05] if i % 2 else None) for i in range(500)]
        self.assertEqual(len(train.choose(rows)), 180)

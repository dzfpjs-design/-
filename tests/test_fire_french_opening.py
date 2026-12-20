"""Training split only. Synthetic filenames and records, no network or field data."""

from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

from scripts import fire_french_opening as src


def row(stamp, pixels=None):
    return {
        "stamp": stamp + 1000,
        "offset": stamp,
        "stem": "x" + str(stamp),
        "boxes": [] if stamp < 0 else [[0.1, 0.1, 0.2, 0.2]],
        "size": [10, 10],
        "sha256": src.digest(["jpeg", stamp]),
        "pixels": str(stamp if pixels is None else pixels),
    }


class FrenchOpening(unittest.TestCase):
    def test_train_split_and_unadjusted_camera_clocks(self):
        records = BytesIO()
        with zipfile.ZipFile(records, "w") as z:
            for split in ("train", "val", "test"):
                for minute, second, mark in (
                    (0, 58, False),
                    (1, 3, True),
                    (1, 21, True),
                ):
                    stem = f"force-06_c-{split}_2024-03-21T10-{minute:02}-{second:02}"
                    z.writestr(
                        f"pyronear2025/data/{split}/c-{split}/labels/{stem}.txt",
                        b"x" if mark else b"",
                    )
        with zipfile.ZipFile(records) as z:
            got = src.candidates(z)
        self.assertEqual(list(got), [("force-06_c-train", "2024-03-21")])
        view = next(iter(got.values()))
        self.assertEqual([r[0] - view[1][0] for r in view], [-5, 0, 18])
        self.assertEqual([r[1] for r in view], [-5, 0, 18])

    def test_strict_open_interval_and_no_restart_after_missing_annotation(self):
        seq = [(t, t >= 0, str(t)) for t in [-451, -450, -59, 0, 59, 60]]
        self.assertEqual([t for _, t, _ in src.select(seq[::-1])], [-450, -59, 0, 59])
        self.assertEqual(src.select([(-60, False, "")] + seq[3:]), [])
        self.assertEqual(src.select(seq[:4] + seq[5:]), [])
        self.assertEqual(src.select([*seq, (10, False, "")]), [])
        with self.assertRaises(ValueError):
            src.select([*seq, seq[0]])

    def test_unknown_and_multiple_boxes(self):
        self.assertEqual(src.boxes(b""), [])
        line = b"1 0.5 0.5 0.5 1\n"
        self.assertEqual(src.boxes(line * 2), [[0.25, 0.0, 0.75, 1.0]] * 2)
        for invalid in [
            b"0 .5 .5 .1 .1",
            b"1 .1 .5 .3 .3",
            b"1 nan .2 .1 .1",
            b"1 .2 .2 .0 .2",
            b"1 .1 .1 .3",
        ]:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                src.boxes(invalid)

    def test_duplicates_are_removed_without_compressing_clocks(self):
        rows = [row(-9), row(0), row(3, 0), row(35)]
        kept, reason = src.unique(rows)
        self.assertIsNone(reason)
        self.assertEqual([r["offset"] for r in kept], [-9, 0, 35])
        self.assertEqual(rows[2]["repeat_of"], 1000)
        self.assertEqual(src.unique(rows[:3])[1], "too_few_marked_frames")
        self.assertEqual(
            src.unique([row(-6), row(0, -6), row(7), row(8)]), ([], "conflicting_marks")
        )
        self.assertEqual(
            src.unique([row(-65), row(-2, -65), row(0), row(7)])[1], "no_recent_history"
        )

    def test_conflicting_group_isolated_and_truth_not_required_for_loading_inputs(self):
        groups = {
            ("camera-a", "2024-01-01"): [row(-9), row(0), row(30)],
            ("camera-b", "2024-01-02"): [row(-4), row(0, -4), row(8), row(9)],
        }
        docs = {name: payload for name, payload, _ in src.documents(groups)}
        self.assertEqual(
            docs["inventory"]["groups"][1]["excluded"], "conflicting_marks"
        )
        self.assertEqual(len(docs["inputs"]), 1)
        self.assertEqual(
            set(docs["inputs"][0]["frames"][0]), {"file", "stamp", "sha256"}
        )
        with TemporaryDirectory() as tmp:
            p = Path(tmp)
            (p / "frames").mkdir(mode=0o700)
            pin = src.freeze(p / "inputs.json", docs["inputs"])
            with patch.object(src, "INPUTS", pin):
                (seq,) = src.sequences(p)
                self.assertEqual(seq.epochs, (991, 1000, 1030))
                seq.identity()
                (p / "inputs.json").write_bytes(b"[]")
                with self.assertRaises(ValueError):
                    src.sequences(p)
            with patch.object(
                src, "LABELS", src.freeze(p / "labels.json", docs["labels"])
            ):
                truth = src.labels(p)[seq.key]
                self.assertEqual(truth["frames"][991], ("unknown", [], seq.hashes[0]))
                self.assertEqual(truth["frames"][1000][0], "smoke")
                self.assertIsNone(truth["gap"])

    def test_cross_view_pixel_repeat_rejected(self):
        with self.assertRaisesRegex(ValueError, "Repeated view"):
            src.documents(
                {
                    ("a", "d"): [row(-1), row(0), row(1)],
                    ("b", "d"): [row(-2), row(0), row(2)],
                }
            )

    def test_wrong_bytes_or_symlink_fail_closed(self):
        with TemporaryDirectory() as tmp:
            p = Path(tmp)
            f = p / "x"
            f.write_bytes(b"1234")
            meta = SimpleNamespace(file_size=4, CRC=zipfile.crc32(b"1234"))
            self.assertEqual(src.verified(f, meta), b"1234")
            (p / "link").symlink_to(f)
            with self.assertRaises(ValueError):
                src.verified(p / "link", meta)
            f.write_bytes(b"1235")
            with self.assertRaises(ValueError):
                src.verified(f, meta)

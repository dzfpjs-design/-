"""The frozen onset clock must not leak to model inputs or invent plume locations."""
from importlib.util import find_spec
from io import BytesIO
from pathlib import Path
import tempfile
import unittest

READY = find_spec("PIL") and find_spec("numpy")
if READY:
    from PIL import Image
    from scripts.fire_unseen import choose, exposures, verify_plan
    from scripts.fire_unseen_seal import answer, bind, sha


ZERO = 1650000000


def anchor(t, *, stamp=None, suffix=""):
    value = ZERO + t if stamp is None else stamp
    name = f"{value}_{t:+06d}.jpg"
    href = name.replace("+", "%2B")
    return f"<a href={href}{suffix}>{name}</a>"


def archive(skip=None):
    return "".join(anchor(t) for t in range(-1200, 301, 60) if t != skip)


@unittest.skipUnless(READY, "Needs the offline image environment")
class UnseenTiming(unittest.TestCase):
    def test_uses_original_seconds_and_consistent_public_filenames(self):
        html = archive(60) + anchor(61)
        base, rows, aliases = exposures(html)
        self.assertEqual((base, len(rows), aliases), (ZERO, 26, False))
        self.assertEqual(rows[21]["t"], 61)
        self.assertEqual(rows[21]["href"], f"{ZERO+61}_%2B00061.jpg")

    def test_offset_alias_must_agree_across_every_exposure(self):
        html = archive(-60) + anchor(-60, suffix="%2B") + anchor(60, stamp=ZERO-60)
        base, rows, aliases = exposures(html)
        self.assertTrue(aliases)
        self.assertEqual(rows[19]["t"], -60)
        self.assertEqual(base, ZERO)
        for bad in (archive(-60) + anchor(60, stamp=ZERO-60), archive() + anchor(10, stamp=ZERO-60)):
            with self.assertRaises(ValueError):
                exposures(bad)

    def test_missing_background_tampering_and_duplicates_block(self):
        for bad in (archive(-180), archive() + anchor(0), archive().replace(".jpg>", ".jpgx>"),
                    archive(0) + anchor(0, stamp=ZERO + 2)):
            with self.assertRaises(ValueError):
                exposures(bad)

    def test_one_view_per_day_priority_is_metadata_only(self):
        a = dict(group="A", aliases=False, frames=[{"t": 0}])
        b = dict(a, group="B")
        c = dict(a, group="0", aliases=True)
        d = dict(a, group="1", frames=[{"t": 1}])
        self.assertEqual(choose({"2": [c], "1": [d, c, b, a]}), [a, c])

    def test_ambiguous_pre_onset_and_missing_boxes_are_not_labeled_clear(self):
        self.assertEqual(answer("k", "d", -2)["box_status"], "pre_onset")
        self.assertEqual(answer("k", "d", -1)["box_status"], "omitted")
        for t in (0, 60, 300):
            row = answer("k", "d", t)
            self.assertEqual((row["box_status"], row["box"], row["boxes"]),
                             ("missing_annotation", None, []))

    def test_bind_separates_labels_and_rechecks_jpeg_digest(self):
        f = BytesIO()
        Image.new("RGB", (640, 480)).save(f, format="JPEG")
        raw = f.getvalue()
        event = dict(group="20250616_Fire_rm-s-mobo-c", zero=ZERO)
        job = dict(stamp=ZERO, t=0, href=f"{ZERO}_%2B00000.jpg")
        received = dict(key=sha((event["group"] + "/" + job["href"]).encode()),
                        digest=sha(raw), bytes=len(raw))
        frame, label = bind(job, event, received, raw)
        self.assertEqual(set(frame), {"size", "stamp", "digest", "file", "group", "site"})
        self.assertEqual(frame["digest"], label["digest"])
        self.assertEqual(frame["file"], f"frames/{sha(raw)}.jpg")
        for corrupt, data in ((job, raw+b"x"), (dict(job, t=2), raw)):
            with self.assertRaises(ValueError):
                bind(corrupt, event, received, data)

    def test_plan_change_blocks_fetch(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            (path / "truth").mkdir()
            (path / "truth/selection.json").write_bytes(b"{}")
            with self.assertRaisesRegex(ValueError, "Plan changed"):
                verify_plan(path)

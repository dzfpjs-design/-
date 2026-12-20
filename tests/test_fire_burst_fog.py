"""No detector runs or reserved clips. Optional local verification of public controls."""

from hashlib import sha256
from importlib.util import find_spec
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless

READY = all(find_spec(k) for k in ("numpy", "cv2", "PIL"))
if READY:
    from scripts import fire_burst_fog as fog


@skipUnless(READY, "Requires image analysis runtime")
class Fog(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name).resolve()
        self.photo = self.folder / "1.jpg"
        self.photo.write_bytes(b"stored input")
        fingerprint = sha256(self.photo.read_bytes()).hexdigest()
        self.frame = dict(
            group=self.folder.name, i=1, pts=25, stamp=60, watch=fingerprint
        )
        self.base = dict(
            watch=fingerprint,
            primary=0.44,
            secondary=0.1,
            alarm=False,
            follow=False,
            weak=True,
            good=True,
            cue=None,
        )
        self.score = dict(
            **self.base,
            stream=self.folder.name,
            pts=25,
            stamp=60,
            i=1,
            existing=True,
            box=[0.1, 0.2, 0.25, 0.3],
            other=None,
        )

    def sample(self, **fields):
        return fog._sample(
            self.folder, self.frame, self.base, dict(self.score, **fields), 1
        )

    def test_exposure_order_is_not_a_real_clock_and_missing_box_is_not_imputed(self):
        row = self.sample()
        self.assertEqual(row["path"], self.photo)
        self.assertIsNone(row["secondary_box"])
        self.assertTrue(row["existing"])
        self.assertFalse(row["follow"] or row["alarm"])
        self.assertFalse({"pts", "stamp", "media", "timestamp"} & row.keys())

    def test_original_alarm_survives_lower_detail(self):
        changed = dict(primary=0.5, alarm=True, weak=False, follow=True)
        self.base.update(changed)
        row = self.sample(**changed, good=False)
        self.assertTrue(row["alarm"] and row["follow"] and row["existing"])
        self.assertFalse(row["good"])

    def test_different_image_or_link_is_not_an_input(self):
        self.photo.write_bytes(b"replaced")
        with self.assertRaises(ValueError):
            self.sample()
        self.photo.unlink()
        copy = self.folder / "other.jpg"
        copy.write_bytes(b"stored input")
        self.photo.symlink_to(copy)
        with self.assertRaises(ValueError):
            self.sample()

    def test_cannot_mix_exposures_or_overwrite_weak_decision(self):
        for change in [
            dict(pts=26),
            dict(stamp=61),
            dict(watch="changed"),
            dict(stream="other"),
            dict(i=4),
            dict(existing=False),
            dict(primary=0.44000001),
            dict(secondary=0.9),
            dict(weak=False),
            dict(alarm=True),
            dict(follow=True),
            dict(box=[0.4, 0.2, 0.1, 0.3]),
            dict(other=[True, 0.2, 0.4, 0.5]),
        ]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.sample(**change)

    @skipUnless(os.environ.get("GA_BURST_FOG_ARCHIVE"), "Optional exposed GWFP records")
    def test_all_previously_exposed_camera_pairs(self):
        data = fog.load(Path(os.environ["GA_BURST_FOG_ARCHIVE"]))
        self.assertEqual(
            set(data), {f"{k}{i:02}" for i in range(1, 11) for k in ("fog", "clear")}
        )
        self.assertEqual(
            len({r["jpeg"] for group in data.values() for r in group}), 3600
        )
        for group in data.values():
            self.assertEqual([r["frame"] for r in group], list(range(180)))
        for kind, counts in (
            ("fog", [8, 11, 60, 1581, 39]),
            ("clear", [19, 38, 142, 1800, 29]),
        ):
            batch = [
                r
                for name, group in data.items()
                if name.startswith(kind)
                for r in group
            ]
            actual = [
                sum(r[k] for r in batch)
                for k in ("alarm", "follow", "existing", "good")
            ]
            actual.append(sum(r["secondary_box"] is None for r in batch))
            self.assertEqual(actual, counts)
            self.assertTrue(
                all(r["secondary_box"] or r["secondary"] < 0.5 for r in batch)
            )

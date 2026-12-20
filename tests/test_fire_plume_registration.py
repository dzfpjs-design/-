"""Check geometric and archival rejection paths without reading operational data."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

try:
    import cv2
    import numpy as np
    from scripts import fire_plume_recover as run
    from scripts import fire_plume_recovery_review as review
except ModuleNotFoundError as exc:
    if exc.name not in {"torch", "numpy", "cv2", "PIL", "scipy"}:
        raise
    raise unittest.SkipTest("needs the offline computer vision environment") from exc


m = run.align


def texture(seed=1):
    values = np.random.default_rng(seed).integers(0, 256, m.SHAPE, dtype=np.uint8)
    return cv2.GaussianBlur(values, (5, 5), 1.2)


def ledger():
    return [
        dict(
            state="history" if i < 3 else "alignment",
            size=[960, 640],
            time=i,
            key=str(i),
            refs=[] if i < 3 else [2, 1, 0],
            source="camera",
        )
        for i in range(4)
    ]


class TestRegistration(unittest.TestCase):
    def test_known_transform_and_local_occlusion(self):
        old = texture(52418)
        for theta, x, scale, expected in [
            (0, 0, 1, "stable"),
            (0, 2, 1, "translation"),
            (1, 4, 1.02, "similarity"),
        ]:
            matrix = cv2.getRotationMatrix2D(tuple(map(float, m.CENTRE)), theta, scale)
            matrix[0, 2] += x
            new = cv2.warpAffine(old, matrix, (m.WIDTH, m.HEIGHT))
            new[50:200, 150:300] = 188
            transform, mode = m.estimate(new, old)
            self.assertEqual(mode, expected)
            np.testing.assert_allclose(
                transform, matrix * np.array([1, 1, 2]), atol=0.2
            )

    def test_scene_cuts_and_large_moves_not_borrowed(self):
        old = texture()
        blank = np.zeros_like(old)
        for different in (
            texture(99),
            blank,
            np.roll(old, 45, axis=1),
            np.flip(old, axis=0).copy(),
            cv2.warpAffine(
                old, cv2.getRotationMatrix2D((240, 160), 0, 1.2), (480, 320)
            ),
        ):
            self.assertIsNone(m.estimate(different, old)[0])
        self.assertEqual(m.estimate(old, blank), (None, "texture"))

    def test_one_static_banner_cannot_establish_camera_stability(self):
        old, new = texture(), texture(2)
        new[:40] = old[:40]
        identity = np.eye(2, 3, dtype=np.float32)
        self.assertFalse(m.tiles(new, old, identity))
        with patch.object(m, "fit", return_value=(identity, "ok")):
            self.assertEqual(m.estimate(new, old), (None, "background"))

    def test_invalid_edges_cannot_suggest_historic_smoke(self):
        y = cv2.resize(texture(), (960, 640))
        dy = np.array([[1.0, 0.0, 0.0], [0.0, 1.0, 16.0]], dtype=np.float32)
        now = (y, texture(), y)
        with patch.object(m, "estimate", return_value=(dy, "translation")):
            record, image, mask = m.recover(now, [(y, texture())] * 3)
        self.assertEqual(record["state"], "recovered")
        self.assertTrue(np.all(image[:16, :, 4:] == 128))
        self.assertFalse(m.visible(mask, [0.1, 0.01, 0.13, 0.05]))
        self.assertTrue(m.visible(mask, [0.1, 0.04, 0.13, 0.05]))

    def test_one_failed_reference_prevents_inference(self):
        y = cv2.resize(texture(), (960, 640))
        with patch.object(
            m,
            "estimate",
            side_effect=[(np.eye(2, 3, dtype=np.float32), "stable"), (None, "motion")],
        ):
            record, image, mask = m.recover((y, texture(), y), [(y, texture())] * 3)
        self.assertEqual(record["modes"], ["stable", "motion"])
        self.assertIsNone(image)
        self.assertIsNone(mask)

    def test_ineligible_predictions_do_not_create_cues(self):
        valid = dict(
            state="recovered",
            visible=True,
            point=dict(score=0.23, box=[0.2, 0.2, 0.25, 0.25]),
        )
        self.assertIsNotNone(review.added(valid, 0.18))
        for v in (
            None,
            dict(state="duplicate"),
            dict(valid, visible=False),
            dict(valid, point=dict(score=0.18, box=[0.2, 0.2, 0.25, 0.25])),
            dict(valid, point=dict(score=0.9, box=[0, 0, 1, 1])),
        ):
            self.assertIsNone(review.added(v, 0.18))

    def test_wrong_camera_future_and_reused_reference_refused(self):
        self.assertEqual(run.blocks(ledger()), [[3]])
        for changes in (
            dict(source="other"),
            dict(key="0"),
            dict(size=[100, 100]),
            dict(time=4),
        ):
            rows = ledger()
            rows[1].update(changes)
            with self.assertRaises(ValueError):
                run.blocks(rows)
        for refs in ([1, 2, 0], [2, 1, 1], [2, -1, 0], [2, 1, 3], []):
            rows = ledger()
            rows[3]["refs"] = refs
            with self.assertRaises(ValueError):
                run.blocks(rows)

    def test_restart_binds_receipt_to_ledger_policy_and_batch(self):
        with TemporaryDirectory() as tmp:
            dest = Path(tmp)
            args = (dest, "sequence", "locked", ledger(), None, None, None)
            value = dict(index=3, state="rejected", modes=["motion"])
            with patch.object(run, "predict", return_value=[value]) as predict:
                key = run.process(*args)
                self.assertEqual(run.process(*args), key)
                self.assertEqual(predict.call_count, 1)
            rows, records = run.restore(dest, "sequence", "locked", key)
            self.assertEqual(rows, ledger())
            self.assertEqual(records, [None, None, None, value])
            with self.assertRaises(ValueError):
                run.restore(dest, "sequence", "different", key)
            (dest / "0.json").write_bytes(b"{}")
            with self.assertRaises(ValueError):
                run.process(*args)


if __name__ == "__main__":
    unittest.main()

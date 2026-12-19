"""Synthetic H.264 frames only. No archived material, model, network or database."""

from datetime import datetime, timedelta
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

try:
    import av
    from PIL import Image
except ModuleNotFoundError:
    av = None

MEDIA_READY = av is not None and av.__version__ == "16.1.0"
if MEDIA_READY:
    from generic_agents import instance_live_video_runner as runner
    from scripts import fire_site_external as external


@unittest.skipUnless(MEDIA_READY, "The frozen external replay requires PyAV 16.1.0 and Pillow")
class ExternalNative(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / "decoded"
        self.native = self.root / "native"

    def image(self, number, group, stamp):
        image = Image.new("RGB", (1280, 720), (16 + number % 7 * 32, 16 + number // 7 * 14, 90))
        image.paste((236, 88, 31), (2 * number, 42, 2 * number + 187, 180))
        buffer = BytesIO()
        image.save(buffer, format="JPEG", quality=94)
        path = self.root / f"{number}.jpg"
        digest = external.store(path, buffer.getvalue())
        clock = datetime(2020, 1, 1) + timedelta(seconds=stamp)
        return dict(file=path.name, digest=digest, group=str(group), size=[1280, 720],
                    clock=clock.isoformat(), elapsed_s=stamp, camera="fixed")

    def test_pixels_come_from_decoder_and_watch_rows_are_unchanged(self):
        rows = [self.image(i, 1, i * 2) for i in range(3)]
        expected = []
        picture = runner.picture

        def inspect(frame):
            expected.append(frame.to_image().tobytes())
            return picture(frame)

        with patch.object(runner, "picture", inspect):
            original = list(external.packet(self.root, self.out, rows))
        self.assertFalse(self.native.exists())
        actual = list(external.packet(self.root, self.out, rows, native_dir=self.native))
        self.assertEqual(original, actual)
        for item, pixels in zip(actual, expected, strict=True):
            rgb = self.native / (item["packet"] + ".rgb")
            self.assertEqual(rgb.read_bytes(), pixels)
            self.assertEqual(len(pixels), 1280 * 720 * 3)
        rgb.write_bytes(b"damaged")
        with self.assertRaises(ValueError):
            list(external.packet(self.root, self.out, rows, native_dir=self.native))
        self.assertEqual(rgb.read_bytes(), b"damaged")

    def test_manifest_follows_deduplicated_order_and_does_not_change_decode_seal(self):
        records = [self.image(i, i // 14, i % 14 * 2) for i in range(111)]
        duplicate = dict(records[0], elapsed_s=1, clock="2020-01-01T00:00:01")
        pin = external.seal(self.root / "inputs.json", [records[0], duplicate, *records[1:]])
        # Check all decoded pixel digests without keeping 300 MB in the test directory.
        stamps = []
        store = external.store

        def measured_store(path, data):
            if path.suffix != ".rgb":
                return store(path, data)
            digest = external.checksum(data)
            self.assertEqual(path.parent, self.native)
            stamps.append(dict(packet=path.stem, rgb=digest, size=[1280, 720]))
            return digest

        with patch.object(external, "INPUT", pin), patch.object(external, "store", measured_store):
            original = external.prepare(self.root, self.out)
            self.assertFalse(stamps)
            actual = external.prepare(self.root, self.out, native_dir=self.native)
        self.assertEqual(original, actual)
        watched = json.loads(external.checked(self.out / "decoded.json", actual))
        self.assertEqual([r["digest"] for r in watched["rows"]], [r["digest"] for r in records])
        self.assertTrue(all(set(r) == {"group", "stamp", "digest", "watch", "size", "packet"}
                            for r in watched["rows"]))
        index = json.loads((self.native / "index.json").read_bytes())
        self.assertEqual(index, stamps)
        self.assertEqual([r["packet"] for r in index], [r["packet"] for r in watched["rows"]])

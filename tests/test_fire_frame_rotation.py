"""The operator, smoke detector and adjacent-frame selector must see one orientation."""
from hashlib import sha256
from importlib.util import find_spec
from io import BytesIO
import os
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, skipUnless

from PIL import Image

from generic_agents.instance_live_video_runner import consecutive, picture, preceding


def frame(angle, t=120, size=(96, 64)):
    def quadrants():
        w, h = size
        image = Image.new('RGB', size)
        for col, row, level in ((0, 0, 20), (1, 0, 80), (0, 1, 150), (1, 1, 220)):
            image.paste((level,)*3, (col*w//2, row*h//2, (col+1)*w//2, (row+1)*h//2))
        return image

    return SimpleNamespace(pts=t, time_base=.001, rotation=angle, width=size[0], height=size[1],
                           to_image=quadrants)


class DisplayMatrixTests(TestCase):
    def test_counterclockwise_quadrants_and_thumbnail_bounds(self):
        for angle, expected in ((0, [20, 80, 150, 220]), (90, [80, 220, 20, 150]),
                                (-90, [150, 20, 220, 80]), (-180, [220, 150, 80, 20])):
            with self.subTest(angle=angle):
                img = Image.open(BytesIO(picture(frame(angle)))).convert('L')
                self.assertEqual(img.size, (64, 96) if abs(angle) == 90 else (96, 64))
                corners = [img.getpixel((x, y)) for y in (8, img.height-8) for x in (8, img.width-8)]
                self.assertTrue(all(abs(a-b) < 3 for a, b in zip(expected, corners, strict=True)))
        self.assertEqual(Image.open(BytesIO(picture(frame(90, size=(1920, 1080))))).size, (405, 720))

    def test_unknown_orientation_preserves_the_scheduled_frame_but_breaks_adjacency(self):
        raw = BytesIO()
        original = frame(0)
        original.to_image().save(raw, format='JPEG', quality=72, optimize=False)
        for angle in (0, 360, 35, None, float('nan')):
            self.assertEqual(picture(frame(angle)), raw.getvalue())
        del original.rotation
        self.assertEqual(picture(original), raw.getvalue())
        seed, _ = consecutive(None, original)
        for angle in (None, 15, 180, float('nan')):
            changed, matches = consecutive(seed, frame(angle, 180))
            self.assertFalse(matches)
            self.assertFalse(consecutive(changed, frame(0, 210))[1])
            self.assertIsNone(preceding((frame(angle), 1.1, 123), frame(0, 190), 1.2, 1, 190000, 100000))
        other, _ = consecutive(None, frame(-90))
        self.assertTrue(consecutive(other, frame(270, 180))[1])
        self.assertFalse(consecutive(other, frame(90, 180))[1])
        self.assertIsNotNone(preceding((frame(-90), 1.1, 123), frame(270, 190), 1.2, 1, 190000, 100000))

    @skipUnless(os.getenv("GA_FIRE_FOG_RESEARCH") and find_spec("av"), "Needs public GWFP v4 clip and PyAV")
    def test_display_matrix_of_public_fixed_camera_clip(self):
        import av
        folder = Path(os.environ["GA_FIRE_FOG_RESEARCH"]) / '补充无明火烟雾'
        data = (folder / 'archive_stationary_Q3' / 'video.mp4').read_bytes()
        self.assertEqual(sha256(data).hexdigest(), '556a1f1eed70312e41253d9717080fd224fbe79255190eda377d6e65269fc17a')
        with av.open(BytesIO(data), mode='r', format='mp4', options={'protocol_whitelist': 'pipe'}) as container:
            stream, = container.streams.video
            stream.thread_count = 2
            current = next(f for i, f in enumerate(container.decode(stream)) if i == 380)
            self.assertEqual(current.rotation, -180)
            self.assertEqual(sha256(picture(current)).hexdigest(),
                             '8bd00b202e458d04cc4587b007b0ee391e918a7e6626018e1d0ed08746f0c35b')

"""Offline color-track checks for the local vision environment."""
from collections import deque
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

try:
    import numpy as np
    from scripts.evaluate_himawari_render import _inspect, _mask, _same_caption, analyze
except ModuleNotFoundError as exc:
    if exc.name not in ('cv2', 'numpy'):
        raise
    raise unittest.SkipTest('requires local vision environment') from exc


class RenderedHimawari(unittest.TestCase):
    def setUp(self):
        self.history = deque(maxlen=2)
        self.image = np.full((70, 90, 3), 70, np.uint8)
        self.keep = np.ones((70, 90), np.uint8)

    def inspect(self):
        return _inspect(self.image, self.keep, (100, 200), self.history)

    def test_station_overlays_and_other_channels_are_masked(self):
        rect = (1112, 62, 2194, 840)
        mask = _mask((962, 2204), rect, True)
        self.assertEqual(mask.shape, (778, 1082))
        self.assertEqual(mask[186 - 62, 1102 + 45 - 1112], 0)
        self.assertEqual(mask[300, 200], 1)
        self.assertEqual(_mask((964, 1282), (10, 65, 1190, 425), False).shape, (360, 1180))

    def test_stable_red_coordinates_and_overlay_rejection(self):
        self.image[4:8, 10:18] = (10, 0, 200)
        self.image[25:30, 38:45] = (0, 0, 250)
        self.keep[25:30, 38:45] = 0
        self.image[20:22] = (255, 255, 255)
        self.image[22:24] = (0, 220, 220)
        self.image[24:25] = (255, 0, 0)
        for _ in range(2):
            self.assertFalse(self.inspect()['stable_regions'])
        self.assertEqual(self.inspect()['stable_regions'],
                         [{'xyxy': [110, 204, 118, 208], 'pixels': 32}])

    def test_darkening_clipping_and_motion_cannot_create_persistence(self):
        for offset in (0, 10, 20):
            self.image[:] = 0
            self.image[:5, offset:offset+5] = (0, 0, 235)
            row = self.inspect()
            self.assertFalse(row['stable_regions'])
            self.assertGreater(row['dark_percent'], 99)
        self.image[:] = (0, 0, 240)
        self.assertTrue(self.inspect()['color_flood'])
        self.assertFalse(self.history)

    def test_held_captions_and_unknown_source(self):
        self.assertTrue(_same_caption(self.image, self.image.copy()))
        self.assertFalse(_same_caption(self.image, self.image + 20))
        with TemporaryDirectory() as root:
            source = Path(root) / '35283.mp4'
            source.write_bytes(b'unrecognized')
            with self.assertRaisesRegex(ValueError, 'Unrecognized'):
                analyze(source)

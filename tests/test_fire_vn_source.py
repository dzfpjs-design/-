"""Synthetic checks for WSDataset selection, recovery and blinded loading."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import zipfile
import zlib

from PIL import Image

from scripts import fire_thai_source as transfer
from scripts import fire_vn_source as vn


def member(name, crc, base=vn.TEST):
    entry = zipfile.ZipInfo(base+name)
    entry.CRC = crc
    return entry


class TestVNSource(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.out = self.root/vn.HOME
        for channel in ('images', 'masks'):
            (self.out/channel).mkdir(parents=True)

    def test_centres_and_gaps_never_cross_boundaries(self):
        self.assertEqual(vn.windows(range(1554, 1620)), [1563, 1585, 1607])
        self.assertEqual(vn.windows(range(2678, 2970)), [2725, 2822, 2919])
        self.assertEqual(vn.windows([1, 2, 3, 5, 6, 7]), [])
        self.assertEqual(vn.windows(range(5)), [0])
        self.assertEqual(vn.windows(range(11)), [1, 6])
        self.assertEqual(vn.windows([*range(8), *range(20, 24)]), [0, 4, 20])

    def test_source_contamination_excludes_entire_camera(self):
        records = [member('smoke_01_frame_0.jpg', 7)]
        records += [member(f'smoke_30_frame_camera_4_12_07_2022_15_03_00_{i}.jpg', i+100)
                    for i in range(12)]
        records += [member(f'smoke_65_smoke_{i:05d}_camera_16preset_2_08-15-2022-11h19m40s.jpg', i+200)
                    for i in range(6)]
        collision = member('frame_camera_4_12_07_2022_15_03_00_100.jpg', 7, vn.TRAIN)
        with patch.object(vn, 'PRIOR', vn.sha(b'00000007')):
            plan, chosen = vn.select(records)
            self.assertEqual(len(chosen), 16)
            self.assertEqual([r['window'] for r in plan['rows'][:12]], [1]*4+[2]*4+[3]*4)
            self.assertTrue(plan['segments'][3]['shortfall'])
            self.assertEqual(vn.select(list(reversed(records)))[0], plan)
            filtered, _ = vn.select(records+[collision])
            self.assertEqual(len(filtered['rows']), 4)
            self.assertEqual({r['camera'] for r in filtered['rows']}, {'cam16'})
            self.assertEqual(filtered['excluded']['cam04 overlaps prior material'], 13)
        with self.assertRaises(ValueError):
            vn.select(records)

    def test_recovery_only_requests_missing_members(self):
        jpg = member('a.jpg', zlib.crc32(b'jpg'))
        png = member('b.png', zlib.crc32(b'png'))
        jpg.file_size = png.file_size = 3
        jobs = {'images/a.jpg': jpg, 'masks/b.png': png}
        (self.out/'images/a.jpg').write_bytes(b'jpg')
        with patch.object(transfer, 'retrieve', return_value=b'png') as download:
            vn.collect(self.out, jobs)
            vn.collect(self.out, jobs)
            download.assert_called_once_with(png)

    def test_labels_cannot_enter_inference_or_be_silently_changed(self):
        key = 'vn-cam04-30-w1-001563'
        row = dict(id=key, group='cam04-30', window=1, frame=1563, camera='cam04')
        plan = dict(rows=[row])
        vn.save(self.out/'plan.json', plan)
        jobs = {}
        for path, mode in [(f'images/{key}.jpg', 'RGB'), (f'masks/{key}.png', 'L')]:
            target = self.out/path
            Image.new(mode, (12, 12)).save(target)
            raw = target.read_bytes()
            entry = member(path, zlib.crc32(raw))
            entry.file_size = len(raw)
            jobs[path] = entry
        with patch.object(vn, 'PLAN', vn.sha((self.out/'plan.json').read_bytes())):
            pin = vn.certify(self.out, plan, jobs)
            self.assertEqual(next(vn.masks(self.root, pin))[0], key)
            (self.out/'masks'/(key+'.png')).write_bytes(b'bad')
            frame, raw = next(vn.images(self.root, pin))
            self.assertEqual(set(frame), {'id', 'group', 'window', 'frame', 'camera',
                                          'width', 'height', 'sha256'})
            self.assertEqual(frame['sha256'], vn.sha(raw))
            with self.assertRaises(ValueError):
                next(vn.masks(self.root, pin))
            with self.assertRaises(ValueError):
                next(vn.images(self.root, 'wrong'))
            (self.out/'images'/(key+'.jpg')).write_bytes(b'bad')
            with self.assertRaises(ValueError):
                next(vn.images(self.root, pin))

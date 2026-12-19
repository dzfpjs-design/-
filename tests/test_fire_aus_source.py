"""AusSmoke acquisition and offline partition checks. No model or network."""
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import zipfile
import zlib

from PIL import Image

from scripts import fire_aus_source as aus


def pair(frame, split='Train'):
    name = f'clip_{frame:06d}-+{frame-10:06d}'
    prefix = 'MultiNatSmokeDataset/'+split+'/AuSmoke/'
    return [zipfile.ZipInfo(prefix+channel+'/'+name+ext)
            for channel, ext in [('images', '.jpg'), ('masks', '.png')]]


def entry(raw):
    info = zipfile.ZipInfo('item')
    info.file_size = len(raw)
    info.CRC = zlib.crc32(raw)
    return info


class TestAusSource(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.out = self.root/aus.HOME
        for name in ('images', 'masks'):
            (self.out/name).mkdir(parents=True)

    def test_fixed_prefix_before_any_scoring(self):
        self.assertEqual(sum(v[2] for v in aus.GROUPS.values()), 70)
        self.assertEqual(sum(v[2] for v in aus.GROUPS.values() if v[1] == 'main'), 36)
        for name in ('20240209_SVF_Arbo_SmokeMachine', 'DJI_TEST_RUN_SMOKE',
                     'demo_day', '00012', 'synthetic', 'FB867_Black'):
            self.assertTrue(aus.exclusion(name))
        entries = pair(100) + pair(18, 'Test') + pair(12)
        with patch.dict(aus.GROUPS, {'clip': ('au01', 'main', 2)}, clear=True):
            plan, jobs = aus.select(entries)
        self.assertIsNone(plan['clock'])
        self.assertIsNone(plan['onset'])
        self.assertEqual([(r['frame'], r['offset']) for r in plan['rows']], [(12, 2), (18, 8)])
        self.assertEqual(len(jobs), 4)

    def test_ambiguous_or_incomplete_pairs_stop_selection(self):
        with patch.dict(aus.GROUPS, {'clip': ('au01', 'main', 1)}, clear=True):
            for invalid in (pair(18)[:1], pair(18) + pair(18, 'Test'),
                            pair(18)[:1]+pair(18, 'Test')[1:]):
                with self.assertRaises(ValueError):
                    aus.select(invalid)

    def test_range_is_bounded_and_member_bound(self):
        buf = BytesIO()
        with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as archive:
            archive.writestr('example', b'raw')
            info = archive.getinfo('example')
        length = info.compress_size + 513
        with patch.object(aus.urllib.request, 'urlopen') as get:
            res = get.return_value.__enter__.return_value
            res.url = aus.URL
            res.status = 206
            res.headers = {'Content-Range': f'bytes 0-{length-1}/{aus.SIZE}'}
            res.read.return_value = buf.getvalue().ljust(length, b'\0')
            self.assertEqual(aus.retrieve(info), b'raw')
            res.read.return_value = res.read.return_value.replace(b'example', b'altered')
            with self.assertRaises(ValueError):
                aus.retrieve(info)
            res.status = 200
            with self.assertRaises(ValueError):
                aus.retrieve(info)
            self.assertEqual(res.read.call_count, 2)

    def test_resume_requests_missing_members_only(self):
        jobs = [('images/key.jpg', entry(b'image')), ('masks/key.png', entry(b'mask'))]
        (self.out/'images/key.jpg').write_bytes(b'image')
        with patch.object(aus, 'retrieve', side_effect=OSError), patch.object(aus.time, 'sleep'):
            with self.assertRaises(ValueError):
                aus.collect(self.out, jobs)
        with patch.object(aus, 'retrieve', return_value=b'mask') as get:
            aus.collect(self.out, jobs)
            aus.collect(self.out, jobs)
            get.assert_called_once_with(jobs[1][1])

    def test_pinned_inference_excludes_labels_and_scoring_verifies_them(self):
        key = 'au01-000012'
        row = dict(id=key, group='au01', cohort='main', frame=12, offset=2,
                   source='test.jpg', split='Test')
        plan = {'rows': [row]}
        aus.save(self.out/'plan.json', plan)
        jobs = []
        for channel, ext, mode in [('images', 'jpg', 'RGB'), ('masks', 'png', 'L')]:
            name = f'{channel}/{key}.{ext}'
            im = Image.new(mode, (3840, 2160))
            if mode == 'L':
                im.putpixel((10, 10), 255)
            im.save(self.out/name)
            jobs.append((name, entry((self.out/name).read_bytes())))
        with patch.object(aus, 'PLAN', aus.sha((self.out/'plan.json').read_bytes())):
            pin = aus.certify(self.out, plan, jobs)
            self.assertEqual(next(aus.masks(self.root, pin))[0], key)
            (self.out/jobs[1][0]).write_bytes(b'corrupt')
            data, jpeg = next(aus.images(self.root, pin))
            self.assertEqual(set(data), {'id', 'group', 'cohort', 'frame', 'offset', 'sha256'})
            self.assertEqual(data['sha256'], aus.sha(jpeg))
            with self.assertRaises(ValueError):
                list(aus.masks(self.root, pin))
            with self.assertRaises(ValueError):
                list(aus.images(self.root, 'wrong'))
            (self.out/jobs[0][0]).write_bytes(b'corrupt')
            with self.assertRaises(ValueError):
                list(aus.images(self.root, pin))

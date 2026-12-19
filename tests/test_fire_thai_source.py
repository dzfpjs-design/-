"""FireSpot blind holdout checks. No network, trained model, or external labels."""
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import zipfile
import zlib

from PIL import Image

from scripts import fire_thai_source as th


def member(stem, split='Test', mask=False):
    channel, ext = ('masks', '.png') if mask else ('images', '.jpg')
    return zipfile.ZipInfo(f'MultiNatSmokeDataset/{split}/FireSpot/{channel}/{stem}{ext}')


def info(raw):
    entry = zipfile.ZipInfo('member')
    entry.file_size = len(raw)
    entry.CRC = zlib.crc32(raw)
    return entry


class TestThaiSource(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.out = self.root/th.HOME
        for name in ('images', 'masks'):
            (self.out/name).mkdir(parents=True)

    def test_blind_to_label_suffix_mask_availability_and_split(self):
        stems = ['01-01-2-031', '01-01-02-012', '01-01-02-043', '01-01-02-055',
                 '01-01-tower-0115', '02-01-tower-031', '02-01-03-032']
        a = [member(s+'-1') for s in stems]
        b = [member(s+'-0', 'Train') for s in reversed(stems)]
        b.append(member(stems[0]+'-0', 'Train', mask=True))
        plan, picked = th.select(a)
        self.assertEqual(th.select(b)[0], plan)
        self.assertEqual(plan['excluded_images'], 2)
        self.assertEqual({r['view']: r['frame'] for r in plan['rows']}, {'02': 31, 'tower': 115})
        self.assertEqual(len(th.members(a, picked)), 2)
        self.assertEqual(len(th.members(b, th.select(b)[1])), 3)

    def test_sha_order_and_ambiguity_are_locked(self):
        items = [member(f'03-02-{view}-012-0') for view in ('01', '02', 'tower', '03')]
        wanted = sorted(('01', '02', 'tower', '03'), key=lambda v: th.sha(('03-02/'+v).encode()))[:2]
        items.extend([member(f'03-02-{wanted[0]}-013-{flag}') for flag in (0, 1)])
        plan, _ = th.select(items)
        self.assertEqual([row['view'] for row in plan['rows']], wanted)
        self.assertEqual([row['frame'] for row in plan['rows']], [12, 12])
        self.assertEqual(plan['ambiguous_images'], 2)
        with self.assertRaises(ValueError):
            th.select(items[:1])

    def test_reference_zeros_are_preserved_and_missing_is_unknown(self):
        entries = [member('01-01-01-015-1'), member('01-01-tower-017-0'),
                   member('01-01-01-015-1', mask=True)]
        plan, picked = th.select(entries)
        th.save(self.out/'plan.json', plan)
        jobs = {}
        for path in th.members(entries, picked):
            im = Image.new('RGB', (17, 23), 'white' if 'tower' in path else 'black')
            im.save(self.out/path)
            jobs[path] = info((self.out/path).read_bytes())
        with patch.object(th, 'PLAN', th.sha((self.out/'plan.json').read_bytes())):
            pin = th.certify(self.out, plan, jobs)
            refs = dict(th.masks(self.root, pin))
            self.assertIsNone(refs['th-01-01-tower-017'])
            self.assertIsNone(Image.open(BytesIO(refs['th-01-01-01-015'])).getbbox())
            (self.out/'masks/th-01-01-01-015.png').write_bytes(b'changed')
            rows = list(th.images(self.root, pin))
            self.assertEqual(len(rows), 2)
            self.assertTrue(all(set(r) == set(th.FIELDS) and r['sha256'] == th.sha(jpeg)
                                for r, jpeg in rows))
            with self.assertRaises(ValueError):
                list(th.masks(self.root, pin))
            with self.assertRaises(ValueError):
                list(th.images(self.root, 'wrong'))
            (self.out/'images/th-01-01-01-015.jpg').write_bytes(b'changed')
            with self.assertRaises(ValueError):
                list(th.images(self.root, pin))

    def test_resume_only_failed_and_no_full_zip_fallback(self):
        jobs = {'images/a.jpg': info(b'cached'), 'masks/a.png': info(b'pending')}
        (self.out/'images/a.jpg').write_bytes(b'cached')
        with patch.object(th, 'retrieve', side_effect=OSError), patch.object(th.time, 'sleep'):
            with self.assertRaises(ValueError):
                th.collect(self.out, jobs)
        with patch.object(th, 'retrieve', return_value=b'pending') as fetch:
            th.collect(self.out, jobs)
            fetch.assert_called_once_with(jobs['masks/a.png'])
        buf = BytesIO()
        with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as archive:
            archive.writestr('small', b'abc')
            item = archive.getinfo('small')
        with patch.object(th.urllib.request, 'urlopen') as get:
            res = get.return_value.__enter__.return_value
            res.status = 200
            with self.assertRaises(ValueError):
                th.retrieve(item)
            res.read.assert_not_called()

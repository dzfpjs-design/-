"""Exercise only synthetic bytes and mocked HTTP responses."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import fire_multinat_directory as md


class TestMultiNatDirectory(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.parts = [b'abc', b'def', b'gh', b'i']
        self.archive = self.root/'small.zip'
        self.archive.write_bytes(b'prefix'+b''.join(self.parts))
        parts = [(f'p{i}.bin', len(data), md.sha(data)) for i, data in enumerate(self.parts)]
        self.pin = md.sha(b''.join(self.parts))
        values = patch.multiple(md, SIZE=15, PARTS=parts, DIRECTORY=self.pin)
        values.start()
        self.addCleanup(values.stop)
        network = patch.object(md.urllib.request, 'urlopen')
        self.get = network.start()
        self.addCleanup(network.stop)

    def test_local_archive_and_copy_from_both_cache_layouts(self):
        self.assertEqual(md.restore(self.root, archive=self.archive), self.pin)
        for i, data in enumerate(self.parts):
            self.assertEqual((self.root/md.CACHE/f'p{i}.bin').read_bytes(), data)
        new = self.root/'copy'
        self.assertEqual(md.restore(new, cache=self.root), self.pin)
        self.assertEqual(md.restore(self.root/'other', cache=new/md.CACHE), self.pin)
        self.assertEqual(md.restore(new), self.pin)
        self.get.assert_not_called()

    def test_offline_rejects_incomplete_or_mutated_input(self):
        with self.assertRaises(ValueError):
            md.restore(self.root)
        self.archive.write_bytes(b'prefixabcdeXghi')
        with self.assertRaises(ValueError):
            md.restore(self.root, archive=self.archive)
        self.assertFalse((self.root/md.CACHE/'p1.bin').exists())
        with self.assertRaises(ValueError):
            md.restore(self.root/'copy', cache=self.root)
        self.archive.write_bytes(b'short')
        with self.assertRaises(ValueError):
            md.restore(self.root, archive=self.archive)
        self.get.assert_not_called()

    def test_resume_repairs_only_corrupt_range(self):
        md.restore(self.root, archive=self.archive)
        path = self.root/md.CACHE/'p1.bin'
        path.write_bytes(b'bad')
        response = self.get.return_value.__enter__.return_value
        response.status, response.url = 206, md.URL
        response.headers = {'Content-Range': 'bytes 9-11/15', 'Content-Length': '3'}
        response.read.return_value = b'xyz'
        with self.assertRaises(ValueError):
            md.restore(self.root, fetch=True)
        self.assertEqual(path.read_bytes(), b'bad')
        self.get.reset_mock()
        response.read.return_value = b'def'
        self.assertEqual(md.restore(self.root, fetch=True), self.pin)
        self.assertEqual(md.restore(self.root, fetch=True), self.pin)
        self.get.assert_called_once()
        self.assertEqual(self.get.call_args.args[0].get_header('Range'), 'bytes=9-11')
        response.read.assert_called_once_with(4)
        with patch.object(md, 'DIRECTORY', 'invalid'):
            with self.assertRaises(ValueError):
                md.restore(self.root)

    def test_rejects_wrong_headers_before_read_and_checks_bounds(self):
        response = self.get.return_value.__enter__.return_value
        response.url = md.URL
        for status, span in [(200, 'bytes 9-11/15'), (206, 'bytes 0-2/15')]:
            response.status, response.headers = status, {'Content-Range': span}
            with self.assertRaises(ValueError):
                md._range(9, 3)
        response.read.assert_not_called()
        response.headers['Content-Range'] = 'bytes 9-11/15'
        for raw in (b'12', b'1234'):
            response.read.return_value = raw
            with self.assertRaises(ValueError):
                md._range(9, 3)
        with patch.object(md, 'SIZE', 43_677_465_490):
            for start, length in ((0, 1), (md.SIZE-20_000_000, 12_000_001), (md.SIZE, 1)):
                with self.assertRaises(ValueError):
                    md._range(start, length)

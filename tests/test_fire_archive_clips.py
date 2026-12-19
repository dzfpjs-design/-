"""Offline checks use no photographs or field events."""
from datetime import datetime
from hashlib import sha256
from pathlib import Path
import tempfile
import unittest

from scripts.fire_archive_clips import chronology,read,ZONE


class ArchiveClock(unittest.TestCase):
    def setUp(self):
        self.base = int(datetime(2026,10,10,9,tzinfo=ZONE).timestamp())
        self.rows = [self.base+60*k for k in range(180)]

    def verify(self,rows,stamp=None):
        raw = ''.join(f'{s}.jpg\n' for s in rows).encode()
        return chronology(raw,'20261010',4,self.base+1900 if stamp is None else stamp)

    def test_requires_unique_ordered_clock_and_context(self):
        self.assertEqual(self.verify(self.rows),self.rows)
        for bad in (self.rows[:-1],self.rows[::-1],[self.base]+self.rows[:-1],self.rows[1:]+[self.base+10800]):
            with self.assertRaises(ValueError):
                self.verify(bad)
        for stamp in (self.base+599,self.rows[-1]-599):
            with self.assertRaises(ValueError):
                self.verify(self.rows,stamp)

    def test_unmatched_discovery_time(self):
        self.rows[31] -= 3
        self.rows[32] += 3
        with self.assertRaises(ValueError):
            self.verify(self.rows,self.base+31*60+30)

    def test_changed_bytes_fail_closed(self):
        with tempfile.TemporaryDirectory() as d:
            file = Path(d)/'clock.txt'
            file.write_bytes(b'first')
            pin = sha256(b'first').hexdigest()
            self.assertEqual(read(file,pin),b'first')
            file.write_bytes(b'other')
            with self.assertRaises(ValueError):
                read(file,pin)

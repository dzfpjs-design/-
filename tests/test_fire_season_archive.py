"""Offline replay must not invent coverage, trust a changed clock, or reset at file boundaries."""
from datetime import datetime, timedelta
from importlib.util import find_spec
import os
from pathlib import Path
from unittest import TestCase, skipUnless

VISION = all(find_spec(k) for k in ('cv2','numpy'))
if VISION:
    from scripts import fire_season_archive as archive, fire_season_cache as cache
    from scripts import fire_season_reference as ref


@skipUnless(VISION, 'Requires offline vision runtime')
class ArchiveTests(TestCase):
    def test_ordinary_clock_rejects_any_missing_or_reordered_source(self):
        t = datetime(2020,1,5,6,0,tzinfo=archive.ZONE)
        seq = [str(int((t+timedelta(minutes=i)).timestamp()))+'.jpg' for i in range(180)]
        def read(items):
            return archive.timestamps('\n'.join(items).encode(),3,'20200105')
        self.assertEqual(len(read(seq)),180)
        for frames in (seq[1:], seq[::-1], seq+[seq[-1]], [seq[1],*seq[1:]]):
            with self.assertRaises(ValueError):
                read(frames)
        with self.assertRaises(ValueError):
            archive.name(('../bm-s','20200105',1))
        with self.assertRaises(ValueError):
            archive.name(('bm-s','20991231',3))

    def test_replay_keeps_history_without_counting_twice(self):
        sequence = list(range(1438))
        rebuilt = []
        for clip,skip in ref.windows(sequence):
            self.assertEqual(clip[:skip],rebuilt[-ref.MEMORY:])
            rebuilt.extend(clip[skip:])
        self.assertEqual(rebuilt,sequence)

    @skipUnless(os.getenv('GA_SEASON_CAMERA_ROOT'),'Requires original source clocks')
    def test_originals_include_a_single_known_two_minute_gap(self):
        all_keys = set()
        for role in cache.SPLITS:
            rows = cache.read(Path(os.environ['GA_SEASON_CAMERA_ROOT']),role)
            self.assertEqual(len(rows),len(cache.SPLITS[role])*180-(2 if role=='sedgwick-n' else 0))
            self.assertFalse(all_keys.intersection(row['digest'] for row in rows))
            all_keys.update(row['digest'] for row in rows)
        self.assertEqual(len(all_keys),7558)

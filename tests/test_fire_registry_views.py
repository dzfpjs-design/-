"""A registration, a viewing direction and a playback interval are different units."""
from collections import Counter, defaultdict
import os
from pathlib import Path
from unittest import TestCase, skipUnless
from unittest.mock import patch
from uuid import UUID

from scripts import fire_registry_views as registry
from scripts.fire_blind_infer import digest


A, B, C = (str(UUID(int=i)) for i in range(1, 4))


class RegistryViews(TestCase):
    def test_cross_snapshot_link_compares_exact_source_fields_including_milliseconds(self):
        raw = '{' + A.upper() + '}'
        old = dict(IrwinID=raw, UniqueFireIdentifier='CA-001', FireDiscoveryDateTime=1700000000123,
                   InitialLongitude=0, InitialLatitude=None, OBJECTID=1)
        new = dict(old, IrwinID=A, OBJECTID=300)
        registry._check_snapshots({raw: old}, {A: new})
        for field, changed in [('UniqueFireIdentifier', 'CA-002'), ('IrwinID', B),
                               ('FireDiscoveryDateTime', 1700000000124),
                               ('InitialLatitude', 0), ('InitialLongitude', None)]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                registry._check_snapshots({raw: old}, {A: dict(new, **{field: changed})})
        for originals, revised in [({raw: old}, {}), ({raw: old, A: old}, {A: new})]:
            with self.assertRaises(ValueError):
                registry._check_snapshots(originals, revised)

    def test_competitors_are_canonical_and_scoped_to_one_view(self):
        event = dict(irwin=A, instrument='Camera-A', station_lat=34, station_lon=-118,
                     center_deg=180, hfov=90, reported=1700000000)
        times = [event['reported'] + 60*i for i in range(-90, 90)]
        context = dict(other=[dict(id=C), dict(id='{'+B+'}')], unplaced=[])
        args = ('prior', event, 'day', times, digest('one'))
        row = registry._view(*args, context)
        self.assertEqual((row['camera'], row['other'], row['unplaced']), ('camera-a', [B, C], []))
        for uid in (A, B):
            with self.assertRaises(ValueError):
                registry._view(*args, dict(context, unplaced=[uid]))
        for clock in (times[1:], [times[1]] + times[1:], [float(times[0])] + times[1:]):
            with self.assertRaises(ValueError):
                registry._view('extra', event, 'day', clock, digest('two'), context)

    def test_merged_clip_binding_rejects_wrong_clock_group_or_digest(self):
        records, captures = [], []
        for i in range(60):
            item = dict(camera='camera', block='day', ids=[i], epochs=[i*60])
            if i < 4:
                item['ids'].append(i+60)
            for uid in item['ids']:
                records.append(dict(uid=uid, block='day', epochs=[i*60]))
            captures.append((item, registry.review.Window(digest(i), (i*60,), ())))
        binding = digest([registry.review.INVENTORY, [c.digest for _, c in captures]])
        with patch.object(registry.review, 'windows', return_value=captures) as load, \
                patch.object(registry.review, 'BINDING', binding):
            linked = registry._bind_clips(None, records)
            load.assert_called_once_with(None, verify_bytes=False)
            self.assertEqual(linked[0], linked[60])
            for field, value in [('epochs', [1]), ('block', 'different'), ('uid', 60)]:
                with self.subTest(field=field), self.assertRaises(ValueError):
                    registry._bind_clips(None, [dict(records[0], **{field: value}), *records[1:]])
            captures[0] = captures[0][0], registry.review.Window(digest('other'), (0,), ())
            with self.assertRaisesRegex(ValueError, 'Changed cross-file inputs'):
                registry._bind_clips(None, records)

    @skipUnless(os.getenv('GA_FIRE_BACKDROP_ROOT'), 'Requires the historical metadata archive')
    def test_locked_views_keep_separate_clocks_and_competitors_without_loading_media(self):
        root = Path(os.environ['GA_FIRE_BACKDROP_ROOT'])
        original_open = Path.open

        def metadata_only(path, *args, **kwargs):
            if path.is_relative_to(root):
                self.assertIn(path.suffix, {'.txt', '.json', '.js'})
            return original_open(path, *args, **kwargs)

        with patch.object(Path, 'open', metadata_only):
            rows = registry.views(root)
        self.assertEqual(Counter((r['kind'], len(r['epochs'])) for r in rows),
                         {('prior', 180):113, ('extra', 180):13, ('boundary', 60):64})
        self.assertEqual((len({r['uid'] for r in rows}), len({r['block'] for r in rows})), (177, 39))
        prior = {r['uid']: r for r in rows if r['kind'] == 'prior'}
        extra = [r for r in rows if r['kind'] == 'extra']
        self.assertEqual(len({r['uid'] for r in extra}), 7)
        self.assertEqual(len({r['uid'] for r in extra if set(r['other']) - set(prior[r['uid']]['other'])}), 6)
        self.assertTrue(all(set(r['unplaced']) <= set(prior[r['uid']]['unplaced']) for r in extra))
        clips = defaultdict(list)
        for row in rows:
            if row['kind'] == 'boundary':
                clips[row['clip']].append(row)
                self.assertEqual([t//60-row['reported']//60 for t in row['epochs']], list(range(-30,30)))
        self.assertEqual(Counter(map(len, clips.values())), {1:56, 2:4})
        self.assertEqual(digest(rows), 'df0b60b19491a7d455106672475a37a17600d27c44279681ecc5f9a0c74968ad')

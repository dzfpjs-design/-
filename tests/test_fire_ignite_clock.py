"""No network, production data or sealed reviews. Local IGNITE material is opt-in."""
from datetime import datetime, timedelta
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import fire_ignite_clock as clock


def examples():
    result = []
    for i in range(4):
        t = datetime(2026, 2, 26, 2, 26, 27) + timedelta(seconds=i)
        result.append(dict(tiff_time_iso=t.strftime(clock.CLOCK),
                           aligned_id=f'{i+1:06d}_'+t.strftime('%Y%m%d_%H%M%S'),
                           video_frame_index=i*30, video_time_s=float(i)))
    return result


class TestIgnite(unittest.TestCase):
    def test_independent_clocks(self):
        rows = examples()
        rows[2].update(video_frame_index=32, video_time_s=32/30)
        rows[3].update(video_frame_index=62, video_time_s=2.1)
        self.assertEqual(clock.times(rows), {
            'rgb_steps_outside_29_to_31': [{'i': 2, 'frame_step': 2}],
            'rgb_index_offset_over_half_frame': [3],
        })

    def test_missing_duplicate_reversed_nan_detached(self):
        for field, bad in [('tiff_time_iso', '2026-02-26 02:26:27'),
                           ('tiff_time_iso', '2026-02-26 02:26:29'),
                           ('aligned_id', '000001_20260226_022628'),
                           ('video_frame_index', 0), ('video_time_s', 0.),
                           ('video_time_s', float('nan'))]:
            rows = examples()
            rows[1][field] = bad
            with self.subTest(field=field, bad=bad), self.assertRaises(ValueError):
                clock.times(rows)

    def test_temperature_boundary_and_pixel_positions(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest('NumPy unavailable')
        dn = np.array([[8828, 8829], [11568, 7191]], dtype=np.uint16)
        mask = np.array([[0, 1], [1, 0]], dtype=np.uint8)
        self.assertEqual(clock.thermal_stats(dn, 2, mask), dict(
            pixels=2, heat_bounds_xyxy=[0, 0, 2, 2], maximum_c=189.57))
        self.assertIsNone(clock.thermal_stats(dn[:1, :1], 0)['heat_bounds_xyxy'])
        with self.assertRaisesRegex(ValueError, 'positions'):
            clock.thermal_stats(dn, 2, 1-mask)
        with self.assertRaisesRegex(ValueError, 'count'):
            clock.thermal_stats(dn, 1)

    def test_isolated_offline_and_pinned(self):
        pin = sha256(b'abc').hexdigest()
        with TemporaryDirectory() as d, patch.object(clock, 'urlopen', side_effect=AssertionError):
            root = Path(d).resolve()
            files = clock.Files(root, False)
            with self.assertRaisesRegex(ValueError, 'Offline'):
                files.read('x', pin)
            (root/'x').write_bytes(b'abc')
            self.assertEqual(files.read('x', pin), b'abc')
            (root/'y').symlink_to(root/'x')
            for path, digest in [('y', pin), ('../x', pin), ('x', '0'*64)]:
                with self.assertRaises(ValueError):
                    files.read(path, digest)
            (root/'review.sqlite').touch()
            with self.assertRaisesRegex(ValueError, 'review'):
                clock.Files(root, False)

    def test_bad_bytes_never_published_and_no_repeated_transfer(self):
        pin = sha256(b'abc').hexdigest()
        with TemporaryDirectory() as d, patch.object(clock, 'urlopen') as fetch, patch.object(clock.time, 'sleep'):
            root = Path(d).resolve()
            files = clock.Files(root, True)
            for payload in (b'abd', b'abc'):
                response = BytesIO(payload)
                response.status = 200
                response.geturl = lambda: clock.URL+'part'
                fetch.return_value = response
                if payload == b'abd':
                    with self.assertRaisesRegex(ValueError, 'digest'):
                        files.read('part', pin)
                    self.assertFalse((root/'part').exists())
                else:
                    for _ in range(2):
                        self.assertEqual(files.read('part', pin), payload)
            self.assertEqual(fetch.call_count, 2)
            self.assertEqual(fetch.call_args.args[0].full_url, clock.ORIGIN+'/resolve/'+clock.REVISION+'/part')
            files.total = 160_000_000
            with self.assertRaisesRegex(ValueError, 'archive size'):
                files.read('other', pin)

    @unittest.skipUnless(os.environ.get('GA_IGNITE_ROOT'), 'No local IGNITE development data')
    def test_local_window(self):
        folder = Path(os.environ['GA_IGNITE_ROOT'])
        with patch.object(clock, 'urlopen', side_effect=AssertionError):
            digest = clock.run(folder)
        self.assertEqual(digest, 'b75f868f5b69815dcc2753dd301af894a9fdfb20799d7badd952fdce35ed9295')
        report = json.loads((folder/'clock.json').read_bytes())
        rows = report['rows']
        self.assertEqual(len(rows), 100)
        self.assertFalse(any(row['pixels'] for row in rows[:39]))
        self.assertEqual(rows[39]['pixels'], 8187)
        self.assertEqual(rows[99]['seconds_from_first_heat'], 60)
        self.assertEqual(rows[99]['rgb_frames_from_first_heat'], 1804)
        self.assertIsNone(report['visible_smoke_onset'])
        for key in ('acceptance', 'training', 'field_evidence'):
            self.assertIs(report[key], False)

    @unittest.skipUnless(os.getenv("GA_IGNITE_ROOT") and os.getenv("GA_IGNITE_SCORES"),
                         "Needs opt-in opened clock and detector receipts")
    def test_matching_flight_exposures_without_turning_heat_into_smoke_truth(self):
        from scripts import fire_uav_radiometry as replay
        from scripts.fire_bench import PRIMARY, SECONDARY
        from scripts.fire_rtdetr_private import verified
        root = Path(os.environ['GA_IGNITE_ROOT']).resolve()
        scores = Path(os.environ['GA_IGNITE_SCORES']).resolve()
        report = json.loads(verified(scores/'uav.json',
            '2adbeeba412bf901282483a2efa9bda7d08b27de3f018a0cf0520787a472466e'))
        plan = json.loads(verified(scores/'uav-plan.json',report['plan']))
        self.assertEqual(plan['source'],replay.CLOCK)
        self.assertEqual(plan['code'],[sha256(Path(s).read_bytes()).hexdigest()
                                      for s in (replay.__file__,replay.thermal.__file__)])
        self.assertEqual(plan['models'],[PRIMARY,SECONDARY])
        self.assertFalse(plan['acceptance'] or plan['training'] or plan['field_evidence'])
        found = set()
        triggers = {'primary':set(), 'secondary':set()}
        for row,event in zip(replay.load(root),report['events'],strict=True):
            rgb,raw,reading = replay.pair(root,row)
            self.assertEqual([event[k] for k in ('i','frame','tiff_time','reading','rgb_sha256','raster_sha256')],
                             [row['i'],row['video_frame_index'],row['tiff_time_iso'],reading,
                              sha256(rgb).hexdigest(),sha256(raw).hexdigest()])
            if reading['pixels_80c']:
                found.add(row['i'])
            for detector,indices in triggers.items():
                if event[detector]>=.5:
                    indices.add(row['i'])
        self.assertEqual(found,set(range(39,42))|set(range(87,94)))
        self.assertEqual(triggers['primary'],{1,2,91,92,93})
        self.assertEqual(len(triggers['secondary']),27)
        self.assertEqual(found & triggers['secondary'],{87,88,92,93})
        self.assertTrue({39,40,41}.isdisjoint(triggers['primary']|triggers['secondary']))

"""Offline GWFP provenance and workload checks. No live service or detector execution."""
from collections import Counter
from importlib.util import find_spec
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch

READY = all(find_spec(name) for name in ('cv2', 'numpy', 'PIL'))
if READY:
    from scripts import fire_extra_fog as fog

BOX = [.25, .25, .27, .27]


def sample(i, **changes):
    row = dict(stream='clip', watch='jpeg', pts=i*5, i=i, stamp=60*i,
               alarm=False, weak=False, follow=False, cue=None, good=True,
               primary=.08, secondary=.11, box=BOX, other=BOX)
    row.update(changes)
    return dict(row, pair=fog.candidate(row))


@unittest.skipUnless(READY, 'Requires the offline image analysis environment')
class TestFireExtraFog(unittest.TestCase):
    def test_visibility_adjustment_uses_image_and_preserves_alarm(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp)
            pin = fog.store(path/'0.jpg', b'image')
            frame = dict(watch=pin, i=0)
            ref = sample(0, watch=pin, cue=BOX, alarm=True)
            with patch('generic_agents.fire_visibility._quality',
                       side_effect=[(False, False, True), (False, False, False)]):
                a, b = fog.current_reference(path, [frame, frame], [ref, ref])
            self.assertEqual(a, dict(ref, good=False, cue=None))
            self.assertEqual(b, ref)
            self.assertTrue(a['alarm'])
            (path/'0.jpg').write_bytes(b'changed')
            with self.assertRaises(ValueError):
                list(fog.current_reference(path, [frame], [ref]))

    def test_baseline_consistency_covers_every_decision_and_exposure(self):
        row = sample(0, cue=BOX)
        frame = dict(row, group=row['stream'])
        fog.verify(frame, row, row)
        for changed in (dict(watch='different'), dict(i=1), dict(pts=1), dict(stamp=60),
                        dict(stream='other'), dict(weak=True), dict(alarm=True), dict(follow=True),
                        dict(good=False), dict(primary=.081), dict(secondary=.111), dict(cue=None),
                        dict(cue=[.25, .26, .27, .27]), dict(pair=True)):
            with self.subTest(fields=list(changed)), self.assertRaises(ValueError):
                fog.verify(frame, row, dict(row, **changed))

    def test_existing_or_unmatched_frames_never_require_a_second_scale(self):
        cases = [sample(i, **change) for i, change in enumerate((
            dict(cue=BOX), dict(alarm=True), dict(follow=True), dict(weak=True),
            dict(good=False), dict(other=None), dict(box=[.1, .1, .6, .6])))]
        self.assertFalse(any(r['pair'] for r in cases))
        self.assertEqual(fog.enlarge(None, None, [], set(), None), {})
        result = list(fog.score(cases, None, {}, None))
        self.assertEqual(fog.count(result)['existing'], 4)
        self.assertEqual(fog.count(result)['screened'], 0)
        with self.assertRaises(ValueError):
            list(fog.score(cases, None, {'0': {}}, None))
        with self.assertRaises(ValueError):
            list(fog.score([sample(0)], None, {}, None))

    def test_wrong_scale_timestamp_or_bytes_cannot_trigger_scoring(self):
        row = sample(0)
        for changed in (dict(pts=1), dict(watch='wrong')):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                list(fog.score([row], None, {'0': dict(dict(pts=0, watch='jpeg'), **changed)}, None))
        with TemporaryDirectory() as tmp:
            path = Path(tmp)
            pin = fog.store(path/'0.jpg', b'expected')
            (path/'0.jpg').write_bytes(b'unexpected')
            with self.assertRaises(ValueError):
                list(fog.score([row], path, {'0': dict(pts=0, watch='jpeg', sha=pin)}, None))

    def test_export_requires_the_original_pts_and_matching_normal_image(self):
        from PIL import Image
        from generic_agents.instance_live_video_runner import picture
        av = MagicMock()
        video = av.open.return_value.__enter__.return_value
        video.streams.video = [MagicMock(frames=2)]
        first, chosen = (MagicMock(pts=i, rotation=0, width=1600, height=1000) for i in range(2))
        chosen.to_image.side_effect = lambda: Image.new('RGB', (1600, 1000), 'green')
        video.decode.return_value = [first, chosen]
        selected = dict(i=1, pts=1, watch=fog.digest(picture(chosen)), size=[1152, 720])
        with TemporaryDirectory() as tmp, patch.dict('sys.modules', {'av': av}):
            path = Path(tmp)
            entry = dict(video=fog.store(path/'video.mp4', b'fixture'))

            def export(row):
                return fog.enlarge(entry, path, [dict(i=0, pts=0), row], {1}, path/'out')

            for change in (dict(pts=2), dict(watch='different'), dict(size=[1280, 800])):
                with self.subTest(change=change), self.assertRaises(ValueError):
                    export(dict(selected, **change))
            result = export(selected)
            self.assertEqual(result['1']['size'], (1280, 800))
            self.assertEqual(result['1']['pts'], 1)
            first.to_image.assert_not_called()

    def test_repeated_location_screening_is_causal_and_resets_per_clip(self):
        # Supply fixed scores only. Earlier evidence can suppress a repeated
        # background candidate, but cannot erase an existing review.
        rows = [sample(0, alarm=True), sample(1, cue=BOX), sample(3)]
        with TemporaryDirectory() as tmp, patch.object(fog.bench, '_decode', return_value='large'):
            path = Path(tmp)
            pin = fog.store(path/'3.jpg', b'frame')
            images = {'3': dict(pts=15, watch='jpeg', sha=pin)}
            net = MagicMock()
            net.primary.return_value = net.secondary.return_value = (.1, BOX)
            result = list(fog.score(rows, path, images, net))
            self.assertEqual(result[-1]['repeated'], 2)
            self.assertEqual(fog.count(result)['cross'], 1)
            self.assertEqual(fog.count(result)['screened'], 0)
            self.assertEqual(fog.count(result)['combined'], 2)
            net.primary.assert_called_once_with('large')
            net.secondary.assert_called_once_with('large')
            fresh, = fog.score(rows[-1:], path, images, net)
            self.assertTrue(fresh['screened'])

    def test_windows_are_counted_per_clip_and_new_frames_can_bridge_episodes(self):
        rows = [dict(sample(i, alarm=i != 5), existing=i != 5, combined=True, cross=i == 5, screened=i == 5)
                for i in (0, 5, 10, 16)]
        result = fog.count(rows)
        self.assertEqual(result['existing_windows'], 3)
        self.assertEqual(result['combined_windows'], 2)
        self.assertEqual(result['screened_windows'], 1)
        self.assertEqual((result + fog.count(rows))['combined_windows'], 4)

    @unittest.skipUnless(os.getenv('GA_FIRE_EXTRA_FOG'), 'Requires the frozen GWFP replay archive')
    def test_validate_camera_pairs_and_historical_workload_without_inference(self):
        totals = Counter()
        for entry, _, frames, scores in fog.sources(Path(os.environ['GA_FIRE_EXTRA_FOG'])):
            totals[entry['item']['kind']] += 1
            for frame, score in zip(frames, scores, strict=True):
                self.assertEqual(frame['watch'], score['watch'])
                totals['frames'] += 1
                totals['alarm'] += score['alarm']
        self.assertEqual(totals, Counter(fog=10, control=10, frames=3600, alarm=27))


if __name__ == '__main__':
    unittest.main()

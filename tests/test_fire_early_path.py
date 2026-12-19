import unittest
from importlib.util import find_spec

from scripts.fire_early_path import Head, aligned, summarize, variants


class PathTests(unittest.TestCase):
    def test_factorial_inputs_share_one_decoder_and_match_the_gateway(self):
        from io import BytesIO
        from types import SimpleNamespace
        from PIL import Image
        from generic_agents.instance_live_video_runner import picture

        source = Image.new('RGB', (1536,1024), (200,125,5))
        paths = dict(variants(source))
        self.assertEqual(set(paths), {'native_png','native_jpeg','resize_png','resize_jpeg'})
        for k, raw in paths.items():
            with Image.open(BytesIO(raw)) as image:
                self.assertEqual(image.size, (1536,1024) if k.startswith('native') else (1080,720))
        ref = picture(SimpleNamespace(width=source.width, height=source.height, to_image=source.copy))
        self.assertEqual(paths['resize_jpeg'], ref)

    def test_geometric_hit_does_not_imply_visible_suggestion_or_alarm(self):
        head = dict(correct=False, peak=.3, match=dict(score=.12, rank=2))
        other = dict(correct=True, peak=.09, match=dict(score=.09, rank=1))
        case = dict(primary=head, secondary=other, alarm=False, cue=False, located=False)
        signaled = dict(case, cue=True, located=False,
                        primary=dict(correct=False, peak=.45, match=None))
        report = summarize([dict(group='a', gateway=case, original=signaled),
                            dict(group='a', gateway=case, original=signaled)])
        self.assertEqual(report['gateway']['best'], [2,1])
        self.assertEqual(report['gateway']['above_floor'], [0,0])
        self.assertEqual(report['gateway']['offered'], [0,0])
        self.assertEqual(report['gateway']['located'], [0,0])
        self.assertEqual(report['original']['offered'], [2,1])
        self.assertEqual(report['original']['located'], [0,0])

    def test_cutoff_uses_any_reference_and_includes_exact_half(self):
        reference = [[.8,.8,.9,.9], [0,0,.5,.5]]
        self.assertTrue(aligned([0,0,.25,.5], reference))
        self.assertFalse(aligned([0,0,.24,.5], reference))
        self.assertFalse(aligned(None, reference))

    @unittest.skipUnless(find_spec('numpy') and find_spec('cv2'), 'Use the detector environment')
    def test_rank_discards_padding_and_uses_the_same_coordinates_as_the_model(self):
        import numpy as np
        head = Head(None)
        # An 8 by 4 photo letterboxed on an 8 by 8 input with two rows of padding.
        head.values = np.array([[[2, 1, 5], [0, 3, 4], [2, 2, 2], [2, 2, 2],
                                 [.8, .7, .05]]], dtype=np.float32)
        answer = head.match((8,4), 8, [[.50,.25,.75,.75]])
        self.assertEqual(answer['rank'], 2)
        self.assertAlmostEqual(answer['score'], .05)
        self.assertIsNone(head.values)

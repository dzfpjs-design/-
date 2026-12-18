"""Fixed native-pixel bins on synthetic eligibility and localization examples."""
import json
from importlib.util import find_spec
from pathlib import Path
import unittest
from unittest.mock import patch

READY = all(find_spec(k) for k in ('cv2','numpy','PIL'))
if READY:
    from scripts.fire_sprout_sizes import evaluate, with_sizes


def photo(n, *truth, t=0, group='north', base=None, size=(1000, 500)):
    return dict(key=f'{n:064x}', t=t, group=group, truth=list(truth), base=base, size=size)


def outputs(rows, boxes):
    return {r['key']: {'probe': box} for r,box in zip(rows, boxes, strict=True)}


@unittest.skipUnless(READY,'Requires the local vision runtime')
class SproutSizes(unittest.TestCase):
    def test_longest_edge_in_original_pixels_and_inclusive_boundaries(self):
        tiny = [.5, .1, .548, .12]  # 48 pixels despite floating point subtraction
        tall = [0.,0.,.01,.192]     # 96 along the shorter image dimension
        frames = [photo(1,tiny), photo(2,tiny,t=60), photo(3,tall),
                  photo(4,[0.,0.,.04801,.01]), photo(5,[0.,0.,.01,.19201])]
        report = evaluate(frames,outputs(frames,[tiny,tiny,tall,None,None]))
        json.dumps(report, allow_nan=False)
        bins = report['buckets']
        for bucket, count in [('le48',2), ('gt48_le96',2), ('gt96',1)]:
            self.assertEqual((bins[bucket]['frames'],bins[bucket]['groups']), (count,1))
        self.assertEqual(report['groups'],1)
        self.assertEqual(bins['le48']['combined']['probe']['iou_frames'],2)
        self.assertEqual(bins['le48']['combined']['probe']['iou_groups'],1)

    def test_multibox_uses_one_bucket_and_any_match_without_overwriting_base(self):
        tiny = [0.,0.,.03,.02]
        large = [.3,.3,.5,.5]
        near = [.35,.35,.4,.4]
        frames = [photo(1,tiny,large), photo(2,large,group='west',base=near)]
        result = evaluate(frames,outputs(frames,[tiny,large]))
        large_bin = result['buckets']['gt96']
        self.assertEqual(result['buckets']['le48']['frames'],0)
        self.assertEqual((large_bin['frames'],large_bin['groups']),(2,2))
        self.assertEqual((large_bin['base']['center_frames'],large_bin['base']['iou_frames']),(1,0))
        combined = large_bin['combined']['probe']
        self.assertEqual((combined['iou_groups'],combined['center_groups']),(1,2))

    def test_fixed_denominator_ignores_controls_and_unmarked_frames(self):
        tiny = [0.,0.,.03125,.03125]  # exactly representable half-IoU edge
        rows = [photo(1,tiny,t=-1), photo(2,tiny,t=61), photo(3), photo(4,tiny,t=60)]
        preds = outputs(rows,[tiny,tiny,tiny,[0.,0.,.015625,.03125]])
        preds['f'*64] = {'probe':tiny}
        report = evaluate(rows,preds)
        self.assertEqual(report['frames'],1)
        self.assertEqual(report['buckets']['le48']['combined']['probe']['iou_frames'],1)
        del preds[rows[-1]['key']]
        with self.assertRaises(ValueError):
            evaluate(rows,preds)

    def test_malformed_geometry_and_duplicate_sources_fail_closed(self):
        for r in [photo(1,[.1,0.,.1,1.]), photo(1,[0.,0.,1.,1.],size=None),
                  photo(1,[0.,0.,1.,1.],size=(1000,0))]:
            with self.assertRaises(ValueError):
                evaluate([r],outputs([r],[None]))
        row = photo(1,[0.,0.,1.,1.])
        with self.assertRaises(ValueError):
            evaluate([row,row],outputs([row],[None]))

    def test_image_sizes_bound_to_frozen_frame_identity(self):
        event = dict(key='a'*64, part='timeline', group='north', stamp=10, file='样本库/p.jpg')
        ref = dict(digest=event['key'], file='p.jpg', group='north', stamp=10, size=[123,89])
        with patch('scripts.fire_sprout_sizes.maps.manifest',
                   side_effect=lambda _,part:[ref] if part=='timeline' else []):
            self.assertEqual(with_sizes(Path('.'),[event])[0]['size'],ref['size'])
            self.assertNotIn('size',event)
            for change in [dict(stamp=11),dict(part='fresh'),dict(size=[89,123]),dict(file='wrong')]:
                with self.assertRaises(ValueError):
                    with_sizes(Path('.'),[dict(event,**change)])

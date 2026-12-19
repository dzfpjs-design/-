"""Image holdout, provenance, position attribution and the area ablation."""
from importlib.util import find_spec
from io import BytesIO
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

READY = all(find_spec(p) for p in ('numpy', 'PIL'))
if READY:
    from PIL import Image
    from scripts import fire_thai_replay as run, fire_thai_audit as audit
    from scripts import fire_smoke_area_check as area

REPORT = 'deed4a26d02786f08ac98fb30c92eb0629489fcb740e485aaa5b68b0769555d3'
DIAGNOSTIC = '83557f8ec443ff90536a0eb5bcb5b1b7f93705f7c551b3567ac4002eb83ac671'


def png(colors):
    buf = BytesIO()
    image = Image.new('RGB', (len(colors), 1))
    image.putdata(colors)
    image.save(buf, 'PNG')
    return buf.getvalue()


@unittest.skipUnless(READY, 'Offline smoke assessment dependencies required')
class TestThaiReplay(unittest.TestCase):
    def test_padding_preserves_coordinate_system_and_corners(self):
        im = Image.new('RGB', (5, 3))
        im.putpixel((4, 2), (1, 2, 3))
        padded = run.even(im)
        self.assertEqual(padded.size, (6, 4))
        self.assertEqual(padded.getpixel((5, 3)), (1, 2, 3))
        self.assertEqual(padded.crop((0, 0, 5, 3)).tobytes(), im.tobytes())
        self.assertIs(run.even(padded), padded)
        last = run.windows((1479, 1109))[-1]
        self.assertEqual(last[2:], (1479, 1109))
        self.assertEqual(run.controls.project(last, (1479, 1109), (0, 0, 1, 1))[2:], [1, 1])

    def test_two_distinct_views_and_no_exposed_group(self):
        rows = [dict(id=i, sha256=str(i), area='01', group=f'01-{i//2:02}', view=str(i % 2))
                for i in range(56)]
        run.validate(rows)
        for values in [dict(group='02-01', area='02'), dict(sha256='1'), dict(view='1')]:
            with self.assertRaises(ValueError):
                run.validate([{**rows[0], **values}, *rows[1:]])

    def test_unknown_empty_and_ambiguous_are_distinct(self):
        self.assertEqual(audit.annotation(None, (1, 1)), (None, 'unknown'))
        self.assertEqual(audit.annotation(png([(0,)*3]), (1, 1)), (None, 'empty'))
        raw = png([(8,)*3, (247,)*3])
        self.assertEqual(audit.annotation(raw, (2, 1))[0].tolist(), [[False, True]])
        for data, shape in [(raw, (1, 2)), (png([(255,)*3]), (1, 1)),
                            (png([(1, 0, 0)]), (1, 1)), (png([(110,)*3]), (1, 1))]:
            with self.assertRaises(ValueError):
                audit.annotation(data, shape)
        known = dict(row={'group': 'g'}, status='valid',
                     methods={'same': dict(proposed=True, centered=True, contact=True)})
        data = audit.describe([known, dict(status='unknown', methods={})])
        self.assertEqual(data['pairs'], 0)
        self.assertEqual(data['methods']['same']['centered'], 1)
        self.assertEqual(data['methods']['same']['at_least_one'], 0)

    def test_decisions_and_inputs_must_match_before_labels(self):
        views = [[(0, None)]*3 for _ in range(5)]
        record = dict(input='fixed', sha='image', views=views, choices=run.choices(views), ms=[1]*5)
        run.validate_output(record, 'fixed', 'image')
        with self.assertRaises(ValueError):
            run.validate_output(record, 'foreign', 'image')
        record['choices']['same'] = [0, 0, 1, 1]
        with self.assertRaises(ValueError):
            run.validate_output(record, 'fixed', 'image')
        with self.assertRaises(ValueError):
            run.choices(views[:-1])
        with patch.object(run.th, 'masks') as masks, patch.object(
                audit, 'checked', return_value=b'{"files":{"extra":1},"input":"a"}'), patch.object(
                run, 'inputs', return_value=[]):
            with self.assertRaisesRegex(ValueError, 'Extra scores'):
                list(audit.records(Path('.'), 'bad'))
            masks.assert_not_called()

    def test_larger_box_can_replace_localized_smoke(self):
        empty = (0, None)
        little, large = [.1, .1, .12, .12], [.5, .1, .7, .3]
        views = [[(.21, little), (.09, little), empty], [(.9, large), empty, (.8, large)],
                 [empty]*3, [empty]*3]
        self.assertEqual(area.compare(views), (little, large))
        self.assertEqual(run.choices([[empty]*3]+views)['same'], little)

    @unittest.skipUnless(os.getenv('GA_FIRE_THAI'), 'Frozen Australian, Thai and control samples required')
    def test_sealed_results(self):
        root = Path(os.environ['GA_FIRE_THAI'])
        out = root/run.HOME
        report = json.loads(run.checked(out/'report.json', REPORT))
        self.assertEqual(audit.evaluate(root, audit.SCORES), report)
        self.assertEqual(report['total']['pairs'], 28)
        self.assertEqual(report['total']['methods']['same']['centered'], 0)
        area_report = json.loads(run.checked(out/'area-comparison.json', DIAGNOSTIC))
        self.assertEqual(area.evaluate(root), area_report)
        self.assertEqual(area_report['counts']['main']['uncapped_center'], 9)
        self.assertEqual(area_report['counts']['thai']['uncapped_center'], 29)

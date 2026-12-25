"""Offline boundary checks. No decoding, model runs, or live evidence."""
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import fire_exposure_pair as pair, fire_exposure_score as score
from scripts.fire_blind_infer import digest, freeze

A = [0, 0, 1/16, 1/16]
HALF = [0, 0, 1/32, 1/16]
FAR = [.25, .25, .3, .3]
PIN = 'a'*64


def result(p=.1, q=.5, box=HALF):
    kind = pair.request(p, A, .05, A)
    row = dict(primary=[p, A], secondary=[.05, A] if .1 <= p < .4 else None,
               size=1 << 20, request=kind, key=PIN, normal=PIN, packet=PIN)
    if kind:
        row['extra'] = 1 << 20
        for k in score.DETAIL:
            row[k] = [q, box]
            row[k+'_sha'] = PIN
    return row


class ExposureTests(unittest.TestCase):
    def test_request_boundaries_and_area(self):
        self.assertEqual(pair.request(.1, A, .05, HALF), 'small')
        self.assertEqual(pair.request(.4, A, 0, None), 'existing')
        edge = [0, 0, .125, .125]
        for p, a, s, b in [(.5, A, .8, A), (.0999, A, .5, A), (.1, A, .0499, A),
                           (.1, A, .5, FAR), (.3, edge, .8, edge), (.4, None, 1, A)]:
            self.assertIsNone(pair.request(p, a, s, b))
        with self.assertRaises(ValueError):
            pair.request(float('nan'), A, 0, None)

    def test_existing_preserved_and_cannot_be_rescued_by_another_variant(self):
        self.assertEqual(score.choices(result(.5)), dict.fromkeys(score.METHODS, A))
        row = result(.4)
        row['native'] = [.1, FAR]
        choices = score.choices(row)
        self.assertIsNone(choices.pop('primary'))
        self.assertTrue(all(box == HALF for box in choices.values()))
        row['high'] = [.8, FAR]
        self.assertFalse(any(score.choices(row).values()))

    def test_independent_small_variants_and_jpeg_cap(self):
        row = result()
        row.update(high=[.499, A], native=[.8, FAR])
        self.assertEqual(score.choices(row), dict(primary=None, existing=None, high=None,
                                                  native=None, larger=HALF))
        row['extra'] += 1
        with self.assertRaisesRegex(ValueError, 'JPEG limit'):
            score.choices(row)
        row['larger'] = None
        self.assertFalse(any(score.choices(row).values()))
        row['secondary'] = [.05, FAR]
        with self.assertRaisesRegex(ValueError, 'request'):
            score.choices(row)

    def test_workload_not_location_and_no_backdating(self):
        def one(index, kind, t, truth):
            return dict(part='events' if t is not None else 'watch', group='x', stamp=index,
                        t=t, kind=kind, truth=truth, choices=score.choices(result()),
                        request='small', oversize=False)
        rows = [one(2, 'annotated', 60, [A]), one(1, 'pre_onset', -1, []),
                one(3, 'missing_annotation', 61, []), one(4, 'watchday', None, []),
                one(304, 'watchday', None, []), one(605, 'watchday', None, [])]
        stats = score.compare(rows)['methods']['native']
        self.assertEqual((stats['early_located'], stats['early_before_60'], stats['first_prompt_correct']),
                         (1, 0, 0))
        self.assertEqual((stats['pre_frames'], stats['day_frames'], stats['day_runs']), (1, 3, 2))
        self.assertEqual(stats['additional_responses']['unmarked']['located_frames'], 0)
        self.assertEqual(stats['additional_responses']['all']['new_groups'], 2)

    def test_bound_row_rejects_missing_pair_or_modified_receipt(self):
        with TemporaryDirectory() as d:
            out = Path(d).resolve()
            (out/'rows').mkdir()
            file = out/'rows'/(PIN+'.json')
            row = dict(plan=PIN, values=result())
            pin = freeze(file, dict(row=row, sha=digest(row)))
            index = dict(plan=PIN, images={PIN: pin})
            self.assertEqual(score.checkpoint(out, index, PIN, PIN), row['values'])
            with self.assertRaisesRegex(ValueError, 'Detached'):
                score.checkpoint(out, index, PIN, 'b'*64)
            with self.assertRaisesRegex(ValueError, 'Detached'):
                score.checkpoint(out, dict(index, plan='c'*64), PIN, PIN)
            file.write_bytes(file.read_bytes()+b' ')
            with self.assertRaisesRegex(ValueError, 'hash'):
                score.checkpoint(out, index, PIN, PIN)

    def test_pinned_plan_and_first_minute_cannot_be_swapped(self):
        from scripts.fire_bench import PRIMARY, SECONDARY
        from scripts.fire_gateway_keyframes import OPTIONS
        with TemporaryDirectory() as d:
            out = Path(d).resolve()
            keys = [f'{i:064x}' for i in range(4767)]
            population = [(k, 'orig', None) for k in keys]
            plan = freeze(out/'plan.json', dict(protocol='opened_same_exposure_v1',
                          input=digest(population), code=sha256(Path(pair.__file__).read_bytes()).hexdigest(),
                          opencv='5.0.0', runtime='1.31.0', models=[PRIMARY, SECONDARY], keyframe=OPTIONS,
                          training=False, acceptance=False, field_evidence=False))
            index = freeze(out/'index.json', dict(plan=plan, images=dict.fromkeys(keys, PIN)))
            first = freeze(out/'first.json', dict(plan=plan, images=dict.fromkeys(keys[1:50], PIN)))
            with patch.multiple(score, INDEX=index, FIRST=first):
                with self.assertRaisesRegex(ValueError, 'Early receipt'):
                    score.receipts(out, population)
                with self.assertRaisesRegex(ValueError, 'plan'):
                    score.receipts(out, population[::-1])

    @unittest.skipUnless(os.getenv('GA_EXPOSURE_REPLAY'), 'Private opened replay not configured')
    def test_local_receipts_read_only(self):
        out = Path(os.environ['GA_EXPOSURE_REPLAY'])
        report = json.loads(score.verified(out/'comparison.json',
                            '75a5351f778034bd86c3afbc22e58812ef1836083c6d594d42fdb80df4426425'))
        with patch.object(pair, 'paired', side_effect=AssertionError):
            rows, pins = score.load(out.parent.parent, out)
            self.assertEqual(report['pins'], pins)
            for key, value in score.compare(rows).items():
                self.assertEqual(report[key], value)

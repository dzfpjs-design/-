"""Frozen one-window localization and auxiliary score separation."""
from hashlib import sha256
import json
import os
from pathlib import Path
from unittest import TestCase, skipUnless

from scripts import fire_crop_localization as probe

BOX = [.2, .1, .3, .2]


def raw(**changes):
    return dict(dict(primary_or_review=False, yolo11n=.2, yolov8s=.5,
                     box=None, second_box=None), **changes)


class CropControls(TestCase):
    def test_do_not_recompute_high_confidence_or_saved_frame(self):
        for item in (raw(primary_or_review=True), raw(yolo11n=.19999, yolov8s=.4999),
                     raw(yolo11n=.0, yolov8s=None)):
            self.assertFalse(probe.candidate(item))
            self.assertIsNone(probe.complete(item, self.fail)['lead'])
        lead = probe.complete(raw(box=BOX), self.fail)
        self.assertEqual(list(lead['lead']), BOX)
        self.assertEqual(lead['recovered'], [])

    def test_restore_only_until_valid_primary_then_stop(self):
        result = probe.complete(raw(), lambda role: (.2, BOX) if role == 'primary' else self.fail(role))
        self.assertFalse(result['mismatch'])
        self.assertEqual(list(result['lead']), BOX)
        self.assertEqual([r['role'] for r in result['recovered']], ['primary'])

    def test_invalid_primary_falls_back_to_secondary_but_mismatch_is_quarantined(self):
        result = probe.complete(raw(box=[0, 0, 1, 1]), lambda _: (.5, BOX))
        self.assertEqual([d['role'] for d in result['recovered']], ['secondary'])
        self.assertTrue(result['lead'])
        changed = probe.complete(raw(), lambda _: (.20000001, BOX))
        self.assertIsNone(changed['lead'])
        self.assertTrue(changed['mismatch'])

    def test_secondary_supplement_filter(self):
        frames = [dict(key=k, part='timeline' if k != 5 else 'clear', base=BOX if k == 1 else None)
                  for k in range(6)]
        old = {0: dict(lead=BOX), 2: dict(mismatch=True), 3: dict(lead=None)}
        self.assertEqual(probe.supplemental_frames(frames, old), [3, 4])

    def test_existing_box_preserved_and_projection_requires_consistent_key(self):
        row = dict(key='A', base=BOX)
        wrong = dict(key='B', score=.9, box=BOX)
        results = {'A': dict(mismatch=False, response=wrong, lead=BOX)}
        self.assertEqual(probe.decision(row, results), BOX)
        with self.assertRaises(ValueError):
            probe.decision(dict(row, base=None), results)
        wrong.update(key='A', box=[.7, .8, .8, .9])
        self.assertIsNone(probe.decision(dict(row, base=None), results))

    def test_daily_exposure_gaps_preserve_camera_day(self):
        def hint(group, stamp, base=False):
            return dict(group=group, stamp=stamp, base=base, reported=BOX)
        spans = probe.episodes([hint('a', 10), hint('a', 310, True), hint('a', 611), hint('b', 10)])
        self.assertEqual([s['frames'] for s in spans], [2, 1, 1])
        self.assertEqual([s['had_base'] for s in spans], [True, False, False])


@skipUnless(os.getenv('GA_FIRE_RESEARCH'), 'Requires the frozen private archives')
class Localization(TestCase):
    def test_iou_endpoint_prior_and_multiple_regions(self):
        row = dict(group='a', key='frame', truth=[[.1, .1, .15, .3], [0, 0, .5, 1]],
                   kind='multiple', seconds=60, reported=[0, 0, 1, 1], base=None)
        result = probe.assess([row, dict(row, kind='pre_onset', seconds=-1, truth=[]),
                               dict(row, seconds=61)])
        self.assertEqual([result[k] for k in ('early_hits', 'early_no_prior', 'hits', 'prior')],
                         [1, 0, 1, 1])

    def test_frozen_results(self):
        base = Path(os.environ['GA_FIRE_RESEARCH']) / '事故核对/单次放大定位'
        def frozen(name, pin):
            raw = (base / (name + '.json')).read_bytes()
            self.assertEqual(sha256(raw).hexdigest(), pin)
            return json.loads(raw)
        original = frozen('predictions', 'a34c19086a7ed1f204e4c73bbb33c2590ecf8dbc10d69dfcb854c721ca560b44')
        lower = frozen('lower', '14b97c44fad1ad03f69ecb69930c3035f8d066a929db00ac927c0dbed58d8dbc')
        self.assertEqual(lower['sections']['strict']['completed'], 90)
        report = frozen('report', '11393fd042a3ce6c27527e10b90c7fc54f0dc0a764747f26ad2fd1e2aaaed915')
        raw = frozen('extended', report['ledger'])
        early = frozen('early', '278e39ae5a1efeb915ecb73d3d00ace06736f0ba3be75b34966eb73de7fbf0e0')
        self.assertEqual(early['ledger'], report['ledger'])
        self.assertEqual([early[k] for k in ('groups', 'frames', 'forwarded', 'overlap', 'matched')],
                         [28, 49, 5, 4, 1])
        self.assertEqual(len(early['proposals']), 7)
        self.assertEqual(sum(r['overlap'] > 0 for r in early['proposals']), 5)
        self.assertEqual(sum(r['overlap'] >= .5 for r in early['proposals']), 2)
        self.assertLess(max(r['score'] for r in early['proposals']), .5)
        extra = {r['key'] for path in (base / 'crops').glob('*.json')
                 for r in json.loads(path.read_bytes())['rows']}
        primary = {k for k, r in original['rows'].items() if r['response']}
        self.assertFalse(primary & extra)
        self.assertEqual(len(extra), raw['counts']['crops'])
        self.assertEqual(report['sections']['expanded']['completed'], len(primary | extra))

    def test_first_minute_blind_spots_are_grouped_across_frames(self):
        root = Path(os.environ['GA_FIRE_RESEARCH'])
        folder = root / '事故核对/单次放大定位'
        predictions = json.loads((folder / 'predictions.json').read_bytes())['rows']
        predictions.update(json.loads((folder / 'extended.json').read_bytes())['rows'])
        self.assertEqual(probe.semantic_pin(predictions), probe.EXPECTED_LEDGERS['expanded'])
        frames, _ = probe.exposures(root)
        early = [r for r in probe.labeled(root, frames) if r['truth'] and 0 <= r['seconds'] <= 60]
        alerted = {r['group'] for r in early if r['base']}
        zoomed = {r['group'] for r in early if predictions.get(r['key'], {}).get('response')}
        neither = {r['group'] for r in early} - alerted - zoomed
        self.assertEqual((len(alerted), len(zoomed), len(alerted & zoomed), len(neither)), (2, 5, 1, 22))

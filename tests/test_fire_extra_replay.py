"""Causal first-smoke evaluation, using only fixture metadata or archived scores."""
from importlib.util import find_spec
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import fire_extra_rule as rule, fire_extra_source as source

ROOT = os.getenv('GA_FIRE_EXTRA_ROOT')
SCORES = 'a602b2b891fb9f085c29c23776452ee1dd04aec9ef746ecd18fcf02b5a580c12'
READY = find_spec('numpy') is not None
if READY:
    from scripts import fire_extra_inputs as inputs, fire_extra_audit as audit


def entry(stamp, offset):
    name = f'{stamp}_{offset:+06d}.jpg'
    return f'<a href={name.replace("+", "%2B")}>{name}</a>'


def frame(stamp=1000, **changes):
    square = [.125, .125, .15625, .15625]
    row = dict(stamp=stamp, stream='one', key=str(stamp), box=square, other=square, big=square, aux=square,
               good=True, alarm=False, weak=False, cue=None, follow=False, secondary=.5, third=.49)
    return {**row, **changes}


class ArchiveClock(unittest.TestCase):
    def test_distinguish_camera_names_and_exclusions(self):
        first = '20220302-Jimfire-0921-stgo-s-mobo-c'
        second = '20230809.111733-BunnieFire-cp-w-mobo-c'
        folders = [second, first, first, '20200906_BobcatFire_wilson-e-mobo-c',
                   '20200831-Fire-lp-n-mobo-m', '20230719.130910-prescribed-lp-e-mobo-c',
                   '20231003.210207-Fallbrook_RV-rm-s-mobo-c']
        page = ''.join(f'<a href="{folder}/index.html">' for folder in folders)
        self.assertEqual(source.folders(page), [first, second])
        self.assertEqual(source.EXTRA.fullmatch(first).groups(), ('20220302', 'Jimfire-0921', 'stgo-s-mobo-c'))
        self.assertEqual(source.EXTRA.fullmatch(second).groups(), ('20230809', 'BunnieFire', 'cp-w-mobo-c'))

    def test_aliases_boundaries_and_onset_first_download_order(self):
        zero = 1650000000
        offsets = (611, 610, 60, 0, -60, -730, -731)
        html = ''.join(entry(zero+t, t) for t in offsets) + entry(zero+60, -60)
        center, frames = source.times(html)
        self.assertEqual(center, zero)
        self.assertEqual([f['t'] for f in frames], [-730, -60, 0, 60, 610])
        self.assertEqual(frames[3]['href'], f'{zero+60}_%2B00060.jpg')
        jobs = source.jobs(dict(selected=[dict(group=g, frames=frames) for g in ('b', 'a')]))
        self.assertEqual([(t, name) for t, name, _, _ in jobs[:6]],
                         [(0, 'a'), (0, 'b'), (-60, 'a'), (-60, 'b'), (60, 'a'), (60, 'b')])
        self.assertEqual(len(set(j[-1] for j in jobs)), len(jobs))

    def test_inconsistent_clock_and_false_aliases(self):
        z = 1650000000
        valid = entry(z, 0) + entry(z+60, 60)
        for suffix in [entry(z+60, 61), entry(z+60, 60), entry(z+120, 119)]:
            with self.subTest(suffix=suffix), self.assertRaises(ValueError):
                source.times(valid + suffix)
        with self.assertRaisesRegex(ValueError, 'No onset'):
            source.times(entry(z-1, -1) + entry(z+61, 61))
        self.assertEqual(source.times(entry(z+60, 60))[0], z)


class FourBoxes(unittest.TestCase):
    def test_missing_invalid_or_separate_boxes(self):
        self.assertTrue(rule.propose(frame(), [])['screened'])
        for key in ('box', 'other', 'big', 'aux'):
            for box in [None, [], [0, 0, 0, .01], [-.01, 0, .01, .01], [0, 0, .1, .1], [0, 0, .03, .03]]:
                with self.subTest(key=key, box=box):
                    result = rule.propose(frame(**{key: box}), [])
                    self.assertEqual(result['pair'], key in ('big', 'aux'))
                    self.assertFalse(result['cross'] or result['screened'])
        far = [0, 0, .03, .03]
        self.assertFalse(rule.propose(frame(big=far, aux=far), [])['cross'])

    def test_preserve_prior_alerts_and_unusable_images(self):
        for field in ('alarm', 'follow', 'weak', 'cue'):
            original = frame(**{field: True})
            self.assertFalse(rule.propose(original, [])['pair'])
            self.assertTrue(original[field])
        self.assertFalse(rule.propose(frame(good=False), [])['screened'])

    def test_history_counts_distinct_exposures_inclusive_endpoints(self):
        history = [frame(279), frame(280), frame(280), frame(600, good=False), frame(881)]
        self.assertEqual(rule.propose(frame(), history),
                         dict(pair=True, cross=True, screened=True, repeated=1))
        history.insert(-1, frame(880))
        self.assertEqual(rule.propose(frame(), history),
                         dict(pair=True, cross=True, screened=False, repeated=2))
        for unsafe in (frame(1000), frame(1001), frame(999, stream='two')):
            with self.assertRaises(ValueError):
                rule.propose(frame(), [unsafe])


@unittest.skipUnless(READY, 'Requires offline vision dependencies')
class FrozenReview(unittest.TestCase):
    def test_no_new_review_for_an_existing_signal(self):
        for key in ('alarm', 'weak', 'cue', 'follow'):
            row = frame(**{key: True})
            marked = audit.add_flags(dict(row, **rule.propose(row, [])))
            self.assertTrue(marked['existing'] and marked['combined'])
            self.assertFalse(marked['screened'])
        row = frame()
        marked = audit.add_flags(dict(row, **rule.propose(row, [])))
        self.assertFalse(marked['existing'] or marked['third_hit'])
        self.assertTrue(marked['combined'] and marked['second'])
        history = [dict(stamp=t, combined=True) for t in (0, 300, 601)]
        self.assertEqual(audit.episodes(history, 'combined'), dict(frames=3, windows=2))

    def test_earliest_clock_controls_all_views_and_own_pre_onset_cannot_count(self):
        def witness(zero, offsets):
            return dict(zero=zero, rows=[dict(t=t, stamp=zero+t, **dict.fromkeys(audit.FLAGS, True))
                                         for t in offsets])
        early = witness(1000, [-2, -1])
        late = witness(1060, [-10, 0])
        result = audit.event_times([late, early], 'alarm')
        self.assertEqual(result, dict(first=60, pre=1))
        checks = audit.cohort([[early, late], [witness(2000, [59])], [witness(3000, [61])]])
        stats = checks['measures']['alarm']
        self.assertEqual((stats['strict_minute'], stats['minute'], stats['clean_minute']), (1, 2, 1))
        self.assertEqual((stats['five'], stats['clean_ten'], stats['prior']), (3, 2, 1))

    def test_missing_changed_or_temporally_inconsistent_score(self):
        with TemporaryDirectory() as directory:
            out = Path(directory)
            base = out/'runs/new'
            base.mkdir(parents=True)
            row = frame()
            good = dict(row, **rule.propose(row, []))
            target = base/'000.json'

            def write(file, data):
                file.write_text(json.dumps(data))
                return audit.digest(file.read_bytes())

            protocol = write(base/'method.json', audit.method('new'))

            def index(value):
                pin = write(target, dict(protocol=protocol, rows=[value]))
                return write(base/'index.json', dict(method=protocol, blocks={'000.json': pin}))

            with patch.object(audit, 'batches', return_value=[([], [row])]):
                pin = index(good)
                self.assertEqual(len(audit.verified(out, 'new', pin)), 1)
                target.unlink()
                with self.assertRaises(FileNotFoundError):
                    audit.verified(out, 'new', pin)
                target.write_bytes(b'{}')
                with self.assertRaisesRegex(ValueError, 'Mismatched file'):
                    audit.verified(out, 'new', pin)
                with self.assertRaisesRegex(ValueError, 'Score mismatch'):
                    audit.verified(out, 'new', index(dict(good, stamp=1111)))
                with self.assertRaisesRegex(ValueError, 'temporal decisions'):
                    audit.verified(out, 'new', index(dict(good, screened=False)))

    @unittest.skipUnless(ROOT, 'Requires frozen public archives')
    def test_rejoin_every_held_out_exposure_without_inference(self):
        out = Path(ROOT)/'独立首烟时序-1219'
        self.assertEqual(len(audit.sources(out, 'new', inputs.material(out))), 952)
        rows = audit.verified(out, 'new', SCORES)
        views = audit.join(out, rows)
        result = audit.summary(views)
        self.assertEqual(len(rows), result['counts']['frames'])
        self.assertEqual(len(rows), 952)
        self.assertEqual([result[name]['n'] for name in ('views', 'matched', 'both')], [42, 12, 3])
        self.assertEqual(sum(v['both'] for v in views), 4)
        self.assertFalse(any(v['strict'] for v in views))

"""Check discrete acquisition phases and optionally audit both full private replays."""
from fractions import Fraction
from hashlib import sha256
import json
import os
from pathlib import Path
from unittest import TestCase, skipUnless

from scripts import fire_clock_probe as probe


class AcquisitionPhase(TestCase):
    def test_skip_missed_deadlines_never_replay_or_burst(self):
        times = [0, 80, 90, 99, 100, 101, 170, 171]
        self.assertEqual(list(probe.fixed_grid(times, 0, 25)), [0, 1, 4, 6])
        self.assertEqual(list(probe.fixed_grid(times, 5, 25)), [1, 6])

    def test_grid_includes_phases_between_original_frames(self):
        result = probe.compare(list(range(11)), '1/10', {'hits': [3]})
        rows = result['phases']
        self.assertEqual([r['start_ms'] for r in rows], ['0', '50', '100', '150', '200'])
        self.assertEqual([r['first'] for r in rows], [0, 1, 1, 2, 2])
        self.assertEqual([r['grid'] for r in rows], [[3], [3], [], [], []])
        self.assertEqual([r['minimum'] for r in rows], [[3], [], [], [], []])

    def test_first_eligible_frame_never_precedes_minimum_interval(self):
        for fps, strides in ((10, (10, 5, 3)), (25, (25, 13, 7))):
            # Nonzero media origin and non-unit timestamp increments.
            clock = [1001 + i * 40 for i in range(73)]
            for hz, stride in zip((1, 2, 4), strides):
                with self.subTest(fps=fps, hz=hz):
                    scale = Fraction(1, 40 * fps)
                    phases = probe.sample_sets(clock, scale, hz)
                    self.assertEqual(len(phases), stride)
                    self.assertEqual(sorted(i for p in phases for i in p), list(range(len(clock))))
                    for start, sequence in enumerate(phases):
                        self.assertEqual(sequence[0], start)
                        for i, j in zip(sequence, sequence[1:]):
                            self.assertGreaterEqual((clock[j] - clock[i]) * scale, Fraction(1, hz))
                            self.assertLess((clock[j-1] - clock[i]) * scale, Fraction(1, hz))

    def test_at_most_one_trigger_per_phase_and_fixed_threshold(self):
        clock = list(range(10))
        rows = [dict(frame=i, pts=i, primary=.5 if i in (1, 4, 7, 9) else .499999)
                for i in clock]
        report = probe.evaluate(clock, '1/10', rows)
        self.assertEqual(report['hits'], [1, 4, 7, 9])
        self.assertEqual(report['rates']['4'],
                         dict(stride=3, offset_hits=[1, 3, 0], seen=2, missed=1))

    def test_reject_discontinuous_or_missing_clocks(self):
        for clock in ([1], [1, 1], [4, 3], [0, 1, 3], [1., 2.]):
            with self.subTest(clock=clock), self.assertRaises(ValueError):
                probe.sample_sets(clock, '1/25', 4)

    def test_reject_missing_swapped_mistimed_and_invalid_scores(self):
        clock = [7, 8]
        rows = [dict(frame=i, pts=t, primary=.4) for i, t in enumerate(clock)]
        altered = [[rows[0], {**rows[1], **delta}] for delta in
                   (dict(pts=9), dict(primary=float('nan')), dict(primary=-.1),
                    dict(primary=1.1), dict(frame=0))]
        for ledger in [rows[:-1], rows[::-1], *altered]:
            with self.subTest(ledger=ledger), self.assertRaises(ValueError):
                probe.evaluate(clock, '1/10', ledger)


@skipUnless(os.getenv('GA_FIRE_CLIPS'), 'Requires private FIRESENSE and inference archives')
class FrozenReplays(TestCase):
    def test_ledger_integrity_legacy_agreement_and_independent_phase_count(self):
        root = Path(os.environ['GA_FIRE_CLIPS']).resolve()
        archive, output = root / 'FIRESENSE', root / '采样相位'
        pin = 'fba4cd555adfdb53060b112e4745adc2187db5e3a026aab027c5feeb7ca63037'
        plan = json.loads(probe.checked(output / 'plan.json', pin))
        self.assertEqual(plan['threshold'], .5)
        report = json.loads(probe.checked(output / 'report.json', '8160cd72d02f3104d210a329fc0fbd58a7e22c0ef854786f91db98bce9feda57'))
        self.assertEqual(report['plan'], pin)
        cadence = json.loads(probe.checked(output / 'cadence.json',
                             '808f8dd41545c1268a651873a580f21658db222b50bd04ecaafcf4c1f3552b5b'))
        self.assertEqual(set(report['results']), set(probe.FILES))
        inputs = probe.archive_inputs(archive, root / '视频响应')
        clips = {e['file']: (e, v, r) for e, v, r in inputs}
        chain = sha256()
        for name in probe.FILES:
            entry, video, old = clips[name]
            key = entry['sha256']
            probe.checked(video, key)
            clock = json.loads(probe.checked(archive / entry['pts_file'], entry['pts_sha256']))
            self.assertEqual(len(clock), entry['decoded_frames'])
            rows = []
            for start in range(0, len(clock), probe.BLOCK):
                path = output / f'{key}-{start:05d}.json'
                raw = probe.checked(path, path.with_suffix('.sha').read_text())
                chain.update(sha256(raw).digest())
                chunk = json.loads(raw)
                self.assertEqual((chunk['plan'], chunk['key']), (pin, key))
                rows.extend(chunk['rows'])
            for sample in old:
                for field in ('sha', 'primary'):
                    self.assertEqual(rows[sample['frame']][field], sample[field])
            result = report['results'][name]
            self.assertEqual(probe.evaluate(clock, entry['time_base'], rows), result)
            comparison = probe.compare(clock, entry['time_base'], result)
            self.assertEqual(comparison, cadence['results'][name])
            # Direct ceiling of every deadline for these regular, faster-than-grid clips.
            from math import ceil
            step = Fraction(entry['time_base'])
            for phase in comparison['phases']:
                t = Fraction(phase['start_ms']) / 1000
                sample = []
                while t <= clock[-1] * step:
                    sample.append(ceil(t / step))
                    t += Fraction(1, 4)
                self.assertEqual(len(sample), phase['grid_frames'])
                self.assertEqual(sorted(set(result['hits']).intersection(sample)), phase['grid'])
                self.assertLessEqual(phase['minimum_frames'], len(sample))
                self.assertTrue(set(phase['matched']).issubset(phase['grid']))
            # Count with a greedy timestamp scan, independent of the stride implementation.
            times = [pts * Fraction(entry['time_base']) for pts in clock]
            for rate in (1, 2, 4):
                counts = []
                interval = Fraction(1, rate)
                for offset, first in enumerate(times):
                    if first - times[0] >= interval:
                        break
                    due, count = first, 0
                    for index in range(offset, len(times)):
                        if times[index] >= due:
                            count += rows[index]['primary'] >= .5
                            due = times[index] + interval
                    counts.append(count)
                self.assertEqual(counts, result['rates'][str(rate)]['offset_hits'])
        self.assertEqual(chain.hexdigest(), '284843cda234bfd74e8fb5a3f96dc97c6eeea8116127aa4d19086f5857a3c84f')

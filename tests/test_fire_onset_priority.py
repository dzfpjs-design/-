"""Tests for single-frame, budget-preserving developmental ranking."""
from collections import Counter
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless

from scripts import fire_onset_priority as study

A = [.10, .10, .20, .20]
B = [.12, .10, .22, .20]
C = [.11, .10, .21, .20]
FAR = [.60, .60, .70, .70]
PAIR = dict(box=C, primary=.2, secondary_box=B, secondary=.50)


class Priority(TestCase):
    def test_no_new_prompts_even_with_dual_support(self):
        self.assertEqual(study.select([None,A,A,B,None,A], PAIR), [None]*4)
        self.assertEqual(study.select([FAR]*6, PAIR), [FAR]*4)

    def test_only_one_medoid_at_original_supplement(self):
        self.assertEqual(study.select([None,None,A,None,A,None], PAIR), [None,A,C,C])

    def test_tie_keeps_original_and_disagreement_never_counts(self):
        for pair in (dict(PAIR, secondary=.499), dict(PAIR, secondary_box=FAR),
                     dict(PAIR, secondary_box=None)):
            self.assertEqual(study.select([None,FAR,A,None,A,None], pair), [None,A,A,None])
        self.assertEqual(study.select([None,A,A,None,A,None], dict(PAIR, secondary=.4)),
                         [None,A,A,A])

    def test_missing_or_false_weak_support_fails_closed(self):
        for pair in (dict(PAIR, primary=.199, secondary=.499), dict(PAIR, box=None, secondary_box=None)):
            with self.assertRaises(ValueError):
                study.select([None,None,A,None,A,None], pair)
        with self.assertRaises(ValueError):
            study.select([None,None,B,None,A,None], PAIR)

    def test_first_prompt_and_early_unknown_are_separate(self):
        labels = [dict(sha256=str(i), stamp=t, boxes=([A] if i else []))
                  for i, t in enumerate((9,10,69))]
        rows = [dict(stamp=f['stamp'], image=f['sha256'], alarm=False, boxes=[box])
                for f, box in zip(labels, [A, FAR, A])]
        values = study.score(rows, labels, 0)
        self.assertEqual((values['before_mark'], values['before_frames'], values['clean']), (1,1,0))
        self.assertEqual((values['hit'], values['accurate_first'], values['off_frames']), (1,0,1))
        # The 60-second endpoint is excluded.
        labels[-1]['stamp'] = rows[-1]['stamp'] = 70
        with self.assertRaises(ValueError):
            study.score(rows, labels, 0)

    def test_cannot_change_existing_snapshot(self):
        with TemporaryDirectory() as dest:
            path = Path(dest).resolve()/'foo.json'
            study.save(path, {'deployed':False})
            with self.assertRaises(ValueError):
                study.save(path, {'deployed':True})


@skipUnless(os.getenv('GA_FIRE_PRIORITY_DEVELOPMENT'), 'Requires opened development decisions')
class FrozenDecisions(TestCase):
    def setUp(self):
        self.root = Path(os.environ['GA_FIRE_PRIORITY_DEVELOPMENT'])
        self.folder = self.root/'连续烟羽与云雾对照-0124'

    def test_frozen_regression(self):
        with TemporaryDirectory() as dest:
            result = study.evaluate(self.folder, self.root/'档案时钟与首烟-0110'/'法国', Path(dest).resolve())
            self.assertEqual(result, '38adce6d5ce4352dd18b39ba2c15582a933c92c227b925bf6b67a40fe30aa888')
            data = study.load(Path(dest).resolve()/'comparison.json', result)
            self.assertEqual(data['changed_frames'], 1)
            total = data['all']['totals']
            self.assertEqual([total[a]['alerts'] for a in study.HEADS], [313,339,339,326])
            self.assertEqual([total[a]['clean'] for a in study.HEADS], [61,58,58,61])
            self.assertEqual(data['all']['changes']['joint-strict']['hit']['lost'], [39])

    def archive(self, part, pin):
        folder = self.folder/('采样-'+part)
        index = study.load(folder/'index.json', pin)
        self.assertEqual(index['part'], part)
        for name, key in index['groups'].items():
            if part == 'video' and not name.startswith('neg'):
                continue
            group = study.load(folder/(name+'.json'), key)
            self.assertEqual(group['name'], name)
            self.assertEqual(group['plan'], index['plan'])
            for flag in study.FLAGS:
                self.assertIs(group[flag], False)
            yield group

    def test_existing_negative_movies_have_no_opportunities(self):
        count = frames = 0
        for g in self.archive('video', '1d1e8cd55a8a5ec579e2ed6bafe4807c2908da1eb9e0fc882d210b5f986d6a39'):
            count += 1
            run, = g['series']['full']
            self.assertFalse(run['alarms'])
            self.assertEqual(run['visited'], list(range(len(g['order']))))
            for i in run['visited']:
                cues = run['cues'].get(str(i), [None]*6)
                self.assertEqual(study.select(cues, {}), [None]*4)
                frames += 1
        self.assertEqual((count, frames), (9,1081))

    def test_weather_retains_all_existing_work_and_adds_none(self):
        # The new ranking cannot add a prompt where joint did not issue one.
        # Do not substitute a missing dual result on an eligible extra frame.
        counts = Counter()
        for g in self.archive('weather', '58ecdc94686bffe3ff9d24383cd7563f882de33c37be0131b5a4073144806cd9'):
            self.assertEqual(len(g['records']), 180)
            for row in g['records']:
                counts.update(images=1, active=int(row['existing']), alarms=int(row['alarm']))
                if not row['existing']:
                    self.assertFalse(row['added'][4])
                    self.assertEqual(study.select([*row['added'], None], {}), [None]*4)
        self.assertEqual(counts, dict(images=3600, active=202, alarms=27))

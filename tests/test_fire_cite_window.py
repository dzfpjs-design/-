"""Shared camera history must never erase an earlier alert or invent an observation."""
from copy import deepcopy
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase,skipUnless

from scripts import fire_cite_window as trial


BOX = [.21,.21,.26,.26]
TILE = [.1,.1,.4,.4]


def stream(times, pending=None):
    return [{m:None if (t,m)==pending else False for m in trial.METHODS} for t in times]


def view(*, times=(0,60,120,180,240,300), begin=0, end=300, left=180, right=240,
         hit=(240,), misses=(0,), annotation=True, disputed=False, roi=BOX):
    rows = stream(times)
    for i,t in enumerate(times):
        for m in trial.METHODS:
            rows[i][m] = None if m=='smokeynet' and t in misses else t in hit
    refs = dict(L=[BOX] if disputed else [], R=[BOX] if annotation else [])
    regions = {m:[v,roi if v else None] for m,v in rows[times.index(right)].items()}
    return trial.camera(list(times),rows,dict(group_first=begin,group_last=end,L=left,R=right),refs,regions)


class Clock(TestCase):
    def test_missing_first_pair_is_startup_only_and_exact_deadline_is_inclusive(self):
        for key in trial.METHODS:
            hit = trial.incident([view()],key)
            self.assertTrue(hit['common_located'] and hit['no_known_dispute'])
            self.assertEqual(hit['lag_s'],dict(from_first_smoke=0,from_last_clear=60))

    def test_early_prompt_before_warmup_cannot_be_deleted(self):
        data = trial.incident([view(hit=(60,240))],'smokeynet')
        self.assertTrue(data['during_warmup'] and data['common_premature'])
        self.assertFalse(data['timed'] or data['common_located'])
        self.assertEqual(data['lag_s']['from_last_clear'],-120)

    def test_missing_pair_at_or_after_last_clear_disqualifies_all_from_common_comparison(self):
        for miss in (180,240):
            values = [view(misses=(0,miss))]
            self.assertTrue(trial.incident(values,'yolo11n')['timed'])
            for key in trial.METHODS:
                self.assertFalse(trial.incident(values,key)['common'])
        self.assertFalse(trial.incident([view(left=120)],'temporal')['ready'])

    def test_previous_and_subsequent_segments_are_not_the_current_segment(self):
        earlier = view(times=(-250,0,60,120,180,240,300,600),hit=(-250,240,600))
        item = trial.incident([earlier],'temporal')
        self.assertTrue(item['prior_prompt'] and earlier['methods']['temporal']['after_group'])
        self.assertEqual(item['first'],240)
        self.assertFalse(item['common_timed'])
        later = view(times=(0,60,120,180,240,300,600),hit=(600,))
        self.assertIsNone(trial.incident([later],'temporal')['first'])
        carry = view(times=(-121,0,60,120,180,240,300))
        self.assertFalse(trial.incident([carry],'temporal')['common'])

    def test_coarse_location_conflict_and_absence_cannot_pass_jointly(self):
        coarse = trial.incident([view(roi=TILE)],'smokeynet')
        self.assertTrue(coarse['common_timed_center'])
        self.assertFalse(coarse['common_located'])
        missing = trial.incident([view(annotation=False)],'temporal')
        self.assertTrue(missing['common_timed'])
        self.assertFalse(missing['examined_first_location'])
        disputed = trial.incident([view(disputed=True)],'temporal')
        self.assertTrue(disputed['common_located'])
        self.assertFalse(disputed['no_known_dispute'])

    def test_same_time_conflict_and_delayed_opening_are_not_repaired_by_another_camera(self):
        values = [view(),view(right=300,hit=(240,300))]
        self.assertFalse(trial.incident(values,'yolo11n')['timed'])
        values = [view(),view(roi=TILE)]
        self.assertFalse(trial.incident(values,'temporal')['common_located'])
        later = view(times=(0,60,120,180,241,300),right=241,hit=(241,))
        self.assertFalse(trial.incident([later],'smokeynet')['timed'])

    def test_malformed_groups_and_wrong_order_rejected(self):
        for times in ((0,60,120,180,240,430,300),(0,60,120,180,180,240,300)):
            with self.assertRaises(ValueError):
                view(times=times)
        with self.assertRaises(ValueError):
            view(times=(0,60,120,180,240,300,380))

    def test_common_controls_never_fill_a_gap_and_rewarm_after_disconnect(self):
        t = [0,60,120,180,240,300,600,660,720,780,840]
        values = stream(t,(240,'smokeynet'))
        for r in values:
            r['temporal'] = True
        old = deepcopy(values)
        metrics = trial.controls(t,values)
        self.assertEqual(metrics['temporal'],dict(all_prompts=11,raw=5,raw_episodes=2,
            paired_s=60,missing=1,prompts=4,episodes=2))
        self.assertEqual(values,old)
        self.assertTrue(all(v['paired_s']==60 for v in metrics.values()))


@skipUnless(os.getenv('GA_FIRE_COMMON_ROOT'),'Requires previously opened CITE-R data')
class Opened(TestCase):
    def test_reproduce_all_groups_and_retry_without_overwriting_previous_results(self):
        root = Path(os.environ['GA_FIRE_COMMON_ROOT'])
        base = root/'同机位连续观测与火场时延-0213'
        with TemporaryDirectory() as temporary:
            import shutil
            out = Path(temporary).resolve()
            shutil.copytree(base/'端点标注',out/'端点标注')
            trial.run(root,out)
            target = out/'first-alert.json'
            self.assertEqual(trial.digest(target.read_bytes()),
                             'b051e53e9fdd4c9e715a4fd45cd9be959ff25261f6bb4a08f2def9f3be166f1b')
            report = json.loads(target.read_bytes())
            self.assertFalse(any(report[k] for k in trial.OFFLINE))
            for m in trial.METHODS:
                result = report['summary']['by_event'][m]
                self.assertEqual((result['common'],result['common_short']),(21,13))
            self.assertEqual(len(report['matched']),3)
            pin = target.read_bytes()
            item = next((out/'端点标注').glob('*.txt'))
            item.write_bytes(b'')
            with self.assertRaises(ValueError):
                trial.run(root,out)
            self.assertEqual(target.read_bytes(),pin)

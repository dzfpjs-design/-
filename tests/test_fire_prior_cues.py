"""Synthetic archive tests. Can run via unittest without a database."""
import hashlib
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from scripts import fire_prior_cues as cues

SMALL = [0, 0, .2, .2]
OTHER = [.7, .7, .9, .9]
BROAD = [0, 0, .5, .3]


def point(t, p=.2, a=SMALL, s=.1, b=None):
    return cues.frame(t, dict(primary=p, box=a, secondary=s, secondary_box=b))


class PriorCues(unittest.TestCase):
    def test_thresholds_and_large_boxes_do_not_suppress_primary(self):
        group = [point(-300, .1, None, .5, SMALL), point(0, .2, BROAD), point(60, .5, BROAD)]
        early = cues.summarize([group], 59)
        self.assertEqual(early['counts']['prior_cue_groups'], 1)
        self.assertEqual(early['counts']['window_broad_only_frames'], 1)
        self.assertEqual(early['local_or_alarm']['cued_groups'], 0)
        full = cues.summarize([group], 60)
        self.assertEqual(full['all_cues']['any_delayed'], 1)
        self.assertEqual(full['local_or_alarm']['any_lost'], 0)
        self.assertEqual(full['counts']['window_alarm_groups'], 1)
        self.assertEqual(full['local_or_alarm']['cued_groups'], 1)
        self.assertFalse(point(0, .199, SMALL, .499, SMALL).boxes)

    def test_continuity_breaks_and_new_local_target(self):
        early = [point(-90), point(0), point(59, .5)]
        self.assertEqual(cues.replay(early, False), (0, True, dict(any=59, continuous=59, spatial=59)))
        for previous in ([point(-91)], [point(-55), point(-1, .1)]):
            self.assertEqual(cues.replay(previous+[point(0)], False)[2],
                             dict(any=None, continuous=0, spatial=0))
        changed = [point(-60), point(0, .20, SMALL, .50, OTHER), point(30)]
        self.assertEqual(cues.replay(changed, False)[2], dict(any=None, continuous=None, spatial=0))
        same = [point(-60), point(0), point(30)]
        self.assertEqual(cues.replay(same, False)[2], dict(any=None, continuous=None, spatial=None))

    def archive(self, times=(-300, 0, 60), change=None):
        files = {}

        def add(name, value):
            raw = json.dumps(value).encode()
            files[name] = raw
            return hashlib.sha256(raw).hexdigest()

        images, scores = [], []
        for i, t in enumerate(times):
            key = f'{i:064x}'
            images.append(dict(group='private-identity', source='manifest', tier='strict', link='private-id',
                               view='private-camera', file='never-open.jpg', stamp=2000+t, key=key, t=t))
            scores.append(dict(key=key, jpeg=f'{i+100:064x}', primary=.2, secondary=.25,
                               box=SMALL, secondary_box=None))
        if change:
            change(images, scores)
        plan = add('protocol.json', dict(models=[cues.PRIMARY, cues.SECONDARY], method=cues.METHOD,
                                        policy=cues.POLICY, overlap=cues.OVERLAP, selection=cues.SELECTION, images=images))
        part = add('000.json', dict(plan=plan, rows=scores))
        index = add('scores.json', dict(plan=plan, parts={'000.json': part}))
        return files, plan, index

    def run_archive(self, files, plan, index):
        with patch.object(Path, 'read_bytes', lambda path: files[path.name]):
            return cues.report(Path('fixture'), plan, index)

    def test_archive_outputs_only_aggregates(self):
        result = self.run_archive(*self.archive())
        self.assertNotIn('private-', json.dumps(result))
        for label, frames in [('0<=t<60', 1), ('0<=t<=60', 2)]:
            groups = result['windows'][label]
            self.assertEqual(groups['all']['counts']['window_frames'], frames)
            for k in ('manifest', 'linked', 'focus', 'strict'):
                self.assertEqual(groups[k]['counts']['groups'], 1)
            self.assertEqual(groups['development']['counts']['groups'], 0)

    def test_external_pins_and_per_block_integrity_required(self):
        files, plan, index = self.archive()
        for name in files:
            with self.subTest(file=name), self.assertRaises(ValueError):
                self.run_archive({**files, name: files[name]+b' '}, plan, index)

    def test_resealed_invalid_samples_fail_closed(self):
        for times in [(-301, 0), (-60, 60), (-30, 0, 0), (0, 1), (-1, 0, 61)]:
            with self.subTest(times=times), self.assertRaises(ValueError):
                self.run_archive(*self.archive(times))
        for change in [lambda a, b: b.reverse(), lambda a, b: b.pop(),
                       lambda a, b: a[1].update(view='different'),
                       lambda a, b: a[1].update(stamp=9000),
                       lambda a, b: b[0].update(box=None),
                       lambda a, b: b[0].update(secondary=float('nan'))]:
            with self.assertRaises(ValueError):
                self.run_archive(*self.archive(change=change))

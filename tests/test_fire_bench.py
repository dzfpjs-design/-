"""Safety and scoring invariants. No network, weights, runtime or site data required."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from scripts import fire_bench as bench
from scripts.fire_bench_report import analyze, report, sequence_score
from scripts.fire_bench_tiles import independent


def frame(k, lid, offset=0, value=.52, **changes):
    base = dict(fire_id=k, site='hill', group=k, view='camera',
                timestamp=5000+offset, t=offset, split='blind', truth=1,
                label_basis='onset', sha256=bench.checksum(str(lid).encode()),
                prediction={'primary':value, 'review':value>=.2})
    return {**base,**changes}


class FireReplay(TestCase):
    def test_event_is_not_camera_or_frame_count(self):
        data = [frame('a', 1), frame('a', 2, offset=15), frame('b', 3, value=.1),
                frame('a', 4, offset=60, site='tower', group='tower-2'),
                frame('b', 5, offset=300, value=.36),frame('c', 6, offset=92),
                frame('b', 7, offset=-20, truth=0),frame('b', 8, offset=-10, truth=0)]
        val = analyze(data, ['primary','review'])['blind_onset']
        self.assertEqual(val['primary']['positive_events']['count'],2)
        self.assertEqual(val['primary']['positive_events']['total'],3)
        self.assertEqual(val['review']['positive_events']['count'],3)
        self.assertEqual(val['primary']['events_hit_within_60s_all']['count'],1)
        self.assertEqual(val['primary']['events_hit_within_60s_all']['total'],3)
        self.assertEqual(val['primary']['events_hit_within_60s_eligible']['total'],2)
        self.assertEqual(val['primary']['negative_frame_triggers']['count'],2)
        self.assertEqual(val['primary']['negative_clips_with_at_least_one_trigger']['count'],1)
        self.assertIsNone(val['primary']['false_alarms_per_camera_day'])

    def test_missing_truth_is_not_a_negative_and_not_a_hit(self):
        val=report([frame('x',1,truth=None)],'primary')
        self.assertIsNone(val['positive_events'])
        self.assertIsNone(val['negative_frame_triggers'])
        self.assertEqual(val['unknown_frames'],1)

    def test_excludes_correlated_evaluation_data_and_repeated_frames(self):
        a=frame('x',1)
        for invalid in (frame('x',2,offset=3,split='development'),frame('y',1),frame('y',3,group='x'),
                        frame('20160711_MLO',3),frame('x',3)):
            with self.subTest(sample=invalid['fire_id']), self.assertRaises(ValueError):
                bench.check_manifest([a,invalid])
        self.assertEqual(bench.check_manifest([frame('x',3,offset=60),a])['x'][0],a)

    def test_camera_or_other_event_cannot_leak_history(self):
        data = [frame('a', i, i) for i in range(23)]+[frame('b',99,50),frame('a',101,70,view='east')]
        lengths=sequence_score(data,lambda seq: len(seq))
        self.assertEqual(lengths[:3],[1,2,3])
        self.assertEqual(lengths[-4:],[20,20,1,1])
        with self.assertRaises(ValueError):
            sequence_score([frame('x',1,3),frame('x',2,2)],len)
        with self.assertRaises(ValueError):
            independent([frame('a',1)],[[frame('b',2)]],True)
        independent([frame('a',1)],[[frame('b',2)]],False)

    def test_refuse_frame_replacement_and_checkpoint_tampering(self):
        with TemporaryDirectory() as directory:
            root=Path(directory).resolve()
            row=frame('a',1,file='one.jpg')
            data={'signature':'key','event':'a','scores':[{'sha256':row['sha256']}]}
            (root/'one.jpg').write_bytes(b'1')
            bench.save(root/'key.json',dict(data, integrity=bench.checksum(bench.encode(data))))
            self.assertEqual(bench._load(root,[row],root,'key'),data['scores'])
            (root/'one.jpg').write_bytes(b'2')
            with self.assertRaises(ValueError):
                bench._load(root,[row],root,'key')
            doc=json.loads((root/'key.json').read_bytes())
            doc['scores'][0]['score']=.99
            bench.save(root/'key.json',doc)
            with self.assertRaises(ValueError):
                bench._load(root,[row],root,'key')
            with self.assertRaises(ValueError):
                bench._read(root,dict(row,file='../outside.jpg'))

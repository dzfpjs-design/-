"""Check interval timing, independent exposure and recovery without a field connection."""
import json
from os import getenv
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from zipfile import crc32

from scripts import fire_cite_archive as source, fire_cite_replay as replay, fire_cite_score as review
from scripts.fire_occurrence_source import digest, verified_json


def observation(t):
    return SimpleNamespace(filename='2019_07_04T12_%02d_%02d.jpg'%divmod(t,60))


def interval(left=15,right=75):
    return dict(L=left,R=right,group_first=10,group_last=375)


class Timing(TestCase):
    def test_upper_and_lower_bounds_are_different(self):
        t = [10,15,75,135,375]
        def when(i):
            return review.onset(t,[j==i for j in range(len(t))],interval())
        self.assertTrue(when(2)['clean_L60'])
        self.assertFalse(when(3)['by_L60'])
        self.assertTrue(when(3)['by_R60'])
        self.assertTrue(when(4)['by_R300'])
        self.assertFalse(when(4)['by_R60'])
        self.assertEqual(when(4)['seconds_from_L'],360)
        self.assertTrue(when(0)['early'])
        self.assertIsNone(when(1)['seconds_from_R'])

    def test_prior_or_ambiguous_prompts_cannot_count_as_clean(self):
        for i in (0,1,2):
            result = review.onset([10,15,20,75],[j in (i,3) for j in range(4)],interval())
            self.assertTrue(result['by_L60'])
            self.assertFalse(result['clean_L60'])
            self.assertEqual(result['ambiguous'],i==2)
            self.assertEqual(result['early'],i<2)
        result = review.onset([0,15,75],[True,False,True],interval())
        self.assertTrue(result['clean_L60'])  # outside the contiguous interval
        with self.assertRaises(ValueError):
            review.onset([10,75],[False,True],interval())

    def test_specialist_needs_two_distinct_exposures(self):
        row = dict(temporal=dict(secondary=.5,response=True,alarm=False), yolo11n=dict(response=False),
                   smokeynet=None)
        d = review.decisions(row,.5)
        self.assertIsNone(d['smokeynet'])
        self.assertTrue(d['yolov8s'] and d['temporal'] and not d['alarm'])
        self.assertFalse(review.onset([15,75],[False,None],interval())['evaluated_60'])
        row['temporal']['alarm']=None
        with self.assertRaises(ValueError):
            review.decisions(row,.5)

        row['temporal']['alarm']=True
        with self.assertRaises(ValueError):
            review.decisions(row,.5)

    def test_missing_endpoints_are_different_from_a_later_available_frame(self):
        partial=review.onset([10,15,75,135],[False,None,None,False],interval())
        self.assertTrue(partial['prior_unavailable'] and partial['evaluated_60'])
        self.assertFalse(partial['evaluated_at_L'] or partial['evaluated_at_R'])
        self.assertFalse(partial['by_R60'])
        with self.assertRaises(ValueError):
            review.onset([10,15,75,75],[False]*4,interval())

    def test_prior_history_can_cross_manual_group(self):
        self.assertFalse(review.cross_gap([10,15,75],interval()))
        for gap in (120,121,180,181):
            self.assertEqual(review.cross_gap([10-gap,10,15,75],interval()),120<gap<=180)

    def test_no_evaluation_is_not_clean_exposure(self):
        n = review.negative([0,60,120,180,240,300,360],[False]*3+[True,None,True,False])
        self.assertEqual(n['episodes'],[180])
        self.assertEqual(n['triggers'],[180,300])
        self.assertEqual(n['exposure_s'],180)
        self.assertEqual(n['paired_s'],60)
        self.assertEqual(n['unavailable'],1)

    def test_reset_after_gap_and_merge_on_elapsed_seconds(self):
        stamps=[0,60,120,180,301,361,421,481,541,601,661,721,781]
        outputs=[True]*9+[False,False,False,True]
        n = review.negative(stamps,outputs)
        self.assertEqual(n['episodes'],[180,481,781])
        self.assertEqual(n['exposure_s'],300)
        with self.assertRaises(ValueError):
            review.negative([1,1],[True,True])

    def test_index_offset_only_at_a_real_break(self):
        items=[observation(t) for t in (0,60,185,245)]
        row=dict(video_relpath='test/fire',interval_seconds='60',
                 L_group_frame_index='0',R_group_frame_index='1')
        for side,item in zip('LR',items[2:]):
            row[side+'_timestamp']=source.stamp(item.filename).isoformat()
            row[side+'_frame']='test/fire/'+item.filename
        self.assertEqual(source.observation('positive',row,items)[1],[2,3])
        with self.assertRaises(ValueError):
            source.observation('positive',row,[items[0],observation(65),*items[2:]])
        with self.assertRaises(ValueError):
            source.observation('positive',dict(row,R_group_frame_index=3),items)

    def test_archive_crc_hash_and_cross_view_collisions(self):
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/'image.jpg'
            raw=b'\xff\xd8a'
            path.write_bytes(raw)
            i=SimpleNamespace(CRC=crc32(raw),file_size=len(raw))
            self.assertEqual(source.verified_jpeg(path,i),digest(raw))
            path.write_bytes(b'\xff\xd8b')
            with self.assertRaises(ValueError):
                source.verified_jpeg(path,i)
        one=SimpleNamespace(key='one',hashes=('a','a','b'))
        self.assertEqual(replay.unique_origins([one]),1)
        with self.assertRaises(ValueError):
            replay.unique_origins([one,SimpleNamespace(key='two',hashes=('b',))])

    def test_resume_rejects_corrupt_packet_and_changed_time(self):
        with TemporaryDirectory() as tmp:
            path=Path(tmp)
            key='f'*32
            images=dict(time=[0],frames=[dict(sha256='a'*64,file='x')])
            rows=[dict(epoch=0,sha256='a'*64,yolo11n={},temporal={},smokeynet=None)]
            item=path/(key+'.json')
            pin=review.infer.freeze(item,dict(rows=rows,run='trial',id=key))
            review.infer.freeze(item.with_suffix('.sha256'),pin)
            args=(path,key,images,'trial',review.infer.digest(rows))
            self.assertEqual(review.packet(*args),rows)
            with self.assertRaises(ValueError):
                review.packet(path,key,dict(images,time=[1]),'trial',args[-1])
            item.write_text(json.dumps({}))
            with self.assertRaises(ValueError):
                review.packet(*args)

    @skipUnless(getenv('GA_CITE_ROOT'),'Private public-data replay not present')
    def test_all_real_epochs_and_label_conflicts(self):
        folder=Path(getenv('GA_CITE_ROOT'))
        entries,images,overlap=review.validate_sources(folder)
        roster=replay.selection(folder)
        self.assertEqual(set(entries),set(roster))
        self.assertEqual(len(overlap['remaining']),11)
        self.assertEqual(len(overlap['distinct_dates']),8)
        self.assertEqual(sum(len(r['frames']) for r in entries.values()),11835)
        self.assertEqual(sum(len(r['frames'])-3 for r in entries.values() if r['role']=='no_smoke'),1646)
        self.assertEqual(sum(review.cross_gap([f['epoch'] for f in r['frames']],r['human'])
                             for r in entries.values() if r['role']=='onset'),2)
        seqs=[]
        for k,entry in roster.items():
            seq=replay.sequence(folder/'frames',k,entry)
            self.assertEqual(list(seq.hashes),[r['sha256'] for r in images[k]['frames']])
            seqs.append(seq)
        self.assertEqual(replay.unique_origins(seqs),3)
        self.assertEqual(verified_json(folder/'replay/plan.json',review.RUN)['policy'],replay.PLAN)
        evidence=verified_json(folder/'绝对时钟/lineage.json',review.LINEAGE)
        self.assertEqual(evidence['remaining_onset'],[])
        self.assertEqual(evidence['remaining_no_smoke'],[])

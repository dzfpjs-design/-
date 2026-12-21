"""Public development panels, isolated clocks and immutable score inputs."""
from collections import Counter
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless

from scripts import fire_short_archive as archive, fire_short_review as review, fire_short_score as score
from scripts.fire_occurrence_source import digest, publish

BOX = [.2,.4,.6,.8]
DATA = os.getenv('GA_FIRE_SHORT_DATA')
ROOT = os.getenv('GA_FIRE_SHORT_ROOT')


def packet(t, value, box=BOX):
    return dict(t=t,refs=[BOX],methods={'temporal':dict(hit=value,box=box if value else None)})


def panel(split, camera, times):
    frames = [dict(t=t,pixels=str(t),old_pixels=False,old_time=False) for t in times]
    return dict(meta=dict(split=split,camera=camera),frames=frames)


class Panels(TestCase):
    def test_wall_clocks(self):
        self.assertEqual(archive.clock('2025-02-15T19:50:42.jpg'),'2025-02-15 19:50:42')
        self.assertEqual(archive.clock('name_2024-02-29T17-20-06.jpg'),'2024-02-29 17:20:06')
        for name in ('2025-02-29T17-20-06.jpg','2024-02-29T24-01-02.jpg','no-timestamp.jpg'):
            with self.assertRaises(ValueError):
                archive.clock(name)

    def test_distinct_exposures(self):
        root = archive.PREFIX
        paths = [root+'train/site/2025-02-15T19:50:42.jpg',root+'test/site/not-a-time.jpg']
        self.assertEqual(len(archive.lookup(paths,{'train/site'})['train/site']),1)
        with self.assertRaises(ValueError):
            archive.lookup([*paths,paths[0].replace(':','-')],{'train/site'})

    def test_only_reviewed_splits(self):
        row = dict(confidence='high', manual_decision='valid_interval', camera_id='a',
                   official_split='test', video_relpath='test/a')
        with self.assertRaisesRegex(ValueError,'panel use'):
            archive.cohort([row],{})

    def test_labels(self):
        name = 'force-06_site-80_2024-02-29T12-17-12.jpg'
        self.assertEqual(score.rectangles(name,b'1 .5 .5 1 1'),[[0,0,1,1]])
        for data in (b'1 .5 .1 .2 .5', b'0 .5 .5 .5 .5', b'1 .5 nan .2 .3', b''):
            with self.assertRaises(ValueError):
                score.rectangles(name,data)

    def test_cross_split_and_midnight(self):
        samples = [panel('train','north',[86399,86400]),panel('val','north',[86500]),
                   panel('train','south',[86500]),panel('train','south',[172800])]
        counts = Counter(f['pixels'] for v in samples for f in v['frames'])
        score.mark_overlap(dict(enumerate(samples)),counts,{('north',0)})
        self.assertEqual([v['cross_split'] for v in samples],[True,True,False,False])
        self.assertEqual([v['prior_day'] for v in samples],[True,False,False,False])
        self.assertEqual([v['duplicate'] for v in samples],[False,True,True,False])

    def test_no_frame_substitution(self):
        with TemporaryDirectory() as directory:
            path = Path(directory)/'original.jpg'
            path.write_bytes(b'swapped')
            with self.assertRaisesRegex(ValueError,'content changed'):
                score.pixels_of(path,digest(b'original'))

    def test_local_sheet(self):
        text = review.render([{'name':'</script><script>test</script>'}])
        self.assertEqual(text.count('</script>'),1)
        self.assertIn("default-src 'none'", text)
        self.assertNotIn('/*PANELS*/',text)


class Timing(TestCase):
    def test_conservative_deadline(self):
        frames = [packet(0,False),packet(50,False),packet(60,True),packet(61,True)]
        at = score.episode(frames,'temporal',0,50)
        self.assertTrue(at['paired_aligned'] and at['from_R_10'])
        self.assertFalse(at['by_L_30'] or at['strictly_before'])
        late = score.episode(frames[:2]+frames[-1:],'temporal',0,50)
        self.assertFalse(late['in_window'] or late['first_aligned'])

    def test_unavailable_history(self):
        unavailable = score.episode([packet(0,None),packet(50,True)],'temporal',0,50)
        self.assertTrue(unavailable['in_window'] and unavailable['prior_missing'])
        self.assertFalse(unavailable['paired'] or unavailable['ready'])
        early = score.episode([packet(-5,True),packet(0,False),packet(50,True)],'temporal',0,50)
        self.assertTrue(early['early'] and early['in_window'])
        self.assertFalse(early['paired'] or early['clean'])

    def test_first_location_cannot_be_replaced(self):
        frames = [packet(0,False),packet(6,True,[0,0,.2,.2]),packet(15,True)]
        at = score.episode(frames,'temporal',0,6)
        self.assertTrue(at['any_aligned'])
        self.assertFalse(at['first_aligned'])
        frames[1]['refs'] = []
        self.assertTrue(score.episode(frames,'temporal',0,6)['first_missing_reference'])

    def test_early_location_cannot_move_the_clock(self):
        early, later = packet(0,True),packet(4,True)
        base = dict(frames=[early,later],meta=dict(left=0))
        self.assertEqual(review.early_regions(base,'temporal')['kind'],'same')
        early['refs'] = []
        self.assertEqual(review.early_regions(base,'temporal'),dict(kind='later',time=0,reference=4))
        later['refs'] = []
        self.assertEqual(review.early_regions(base,'temporal')['kind'],'unknown')
        self.assertFalse(score.episode(base['frames'],'temporal',0,4)['paired'])

    def test_sparse_history(self):
        self.assertTrue(score.history_flags([0,20,40],0)['sampled_minute'])
        self.assertFalse(score.history_flags([0,20,41,60],0)['sampled_minute'])
        self.assertFalse(score.history_flags([0,20],0)['sampled_minute'])
        for times in ([0,0,5],[0,5,4],[0,2,5],[0,61]):
            with self.assertRaises(ValueError):
                score.episode([packet(t,False) for t in times],'temporal',0,times[-1])

    def test_disputed_not_negative(self):
        p = dict(refs=[BOX],methods={m:dict(hit=True) for m in score.ARMS})
        flags = score.case_summary([p],dict(kind='no_visible_smoke'))
        self.assertEqual(flags['methods']['temporal'],dict(positive=1,available=1))
        self.assertNotIn('false_alarm',flags)
        with self.assertRaises(ValueError):
            score.case_summary([p],dict(kind='negative'))


@skipUnless(DATA and ROOT,'Requires previously opened development archives')
class Development(TestCase):
    def test_exact_frozen_decisions(self):
        cases = score.collect(Path(ROOT),Path(DATA))
        results = score.summary(list(cases.values()))
        self.assertEqual([results[k]['count'] for k in ('train','val','isolated_camera_days','disputed')],
                         [46,29,26,92])
        self.assertEqual([results['all']['methods'][m]['paired_aligned'] for m in score.ARMS],
                         [42,49,41,0,41])
        self.assertEqual(results['all']['methods']['smokeynet']['ready'],0)
        with TemporaryDirectory() as tmp:
            target = Path(tmp)/'paired.json'
            publish(target,dict(results=results,panels=cases,run=score.INDEX,truth=score.TRUTH,
                                sources=score.PRIOR,acceptance=False,field_evidence=False,training=False))
            self.assertEqual(digest(target.read_bytes()),review.COMPARISON)
        records = review.read(Path(DATA))
        self.assertEqual(len(records),167)
        self.assertEqual(Counter(v['early']['temporal']['kind'] for v in records
                                 if v.get('early',{}).get('temporal')),
                         Counter(same=9,later=6,different=7))

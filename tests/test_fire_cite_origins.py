"""The camera clock, an annotation file and a visual judgment are distinct observations."""
from os import getenv
from pathlib import Path
from unittest import TestCase, skipUnless

from scripts import fire_cite_origins as study
from scripts.fire_occurrence_source import verified_json


def row(t, suffix):
    return dict(epoch=t, original=f'{t}{suffix}.jpg', frame=f'test/sample/{t}.jpg')


class Origins(TestCase):
    def test_no_backfilling_an_incomplete_or_inconsistent_clock(self):
        t = 1_600_000_000
        seq = [row(t, '_-00060'), row(t+120, '_%2B00060')]
        self.assertEqual(study.archive_time(seq), t+60)
        self.assertIsNone(study.archive_time([row(t, '')]))
        for other in [row(t+120, ''), row(t+120, '_+00059'), row(t+120, '_--0060'),
                      dict(row(t+120, '_+00060'), epoch=t+119)]:
            with self.assertRaises(ValueError):
                study.archive_time([seq[0], other])

    def test_interrupted_annotations_do_not_make_an_unlabeled_frame_clear(self):
        t = 1_600_000_000
        seq = [row(t, '_-00030'), row(t+60, '_+00030'), row(t+120, '_+00090')]
        case = dict(left=t+60, right=t+120, frames=[dict(t=r['epoch']) for r in seq])
        files = {f'pyronear2025/data/test/sample/labels/{n}.txt' for n in (t, t+120)}
        result = study.timing(case, seq, files)
        self.assertTrue(result['before_left'] and result['right_label'])
        self.assertFalse(result['left_label'] or result['sampled'])
        self.assertNotIn('methods', result)
        self.assertEqual(result['first_label'], t)
        case['frames'].pop(0)
        self.assertEqual(study.timing(case, seq, files)['first_label'], t+120)

    def test_zero_to_sixty_inclusive_no_missing_as_negative(self):
        data = [dict(t=t, flags=[v]) for t, v in ((8, True), (9, None), (69, True), (70, False))]
        self.assertEqual(study.response(data, 9, 0), dict(available=True, trigger=True, prior=True))
        self.assertEqual(study.response(data, 71, 0), dict(available=False, trigger=False, prior=True))
        self.assertFalse(study.response(data[:2], 9, 0)['available'])
        self.assertFalse(study.response(data, 70, 0)['trigger'])

    def test_pixel_geometry_and_omission(self):
        small = [.4, .4, .6, .6]
        large = study.pixel_box([0, 0, 1600, 1200], 1600, 1200)
        self.assertIsNone(study.box_match(small, None))
        metrics = study.box_match(small, large)
        self.assertTrue(metrics['center'])
        self.assertAlmostEqual(metrics['area_ratio'], 25)
        self.assertLess(metrics['iou'], .5)
        with self.assertRaises(ValueError):
            study.pixel_box([0, 0, 1600, 1200], 1280, 960)
        frame = dict(flags=[True, True], boxes=[small, small], ref=small)
        scores = dict(mirror_score=.5, native_score=.49, mirror_box=small, native_box=small)
        pair = dict(width=1600, height=1200, yolo11n=scores, yolov8s=scores)
        label = 'camera/1600000000_+00000'
        for banned, skipped in (({'camera'}, set()), (set(), {label})):
            refs = ('camera', ({label:[0, 0, 1600, 1200]}, banned, skipped))
            result = study.detail(frame, row(1_600_000_000, '_%2B00000'), pair, refs)
            self.assertTrue(result['correction'])
            self.assertIsNone(result['older'])
            self.assertIsNone(result['detectors'][0]['box'])
            self.assertEqual(result['detectors'][0]['mirror_match'], 1.)

    @skipUnless(getenv('GA_CITE_NATIVE'), 'Private comparison required')
    def test_paired_sources_and_outputs(self):
        directory = Path(getenv('GA_CITE_NATIVE'))
        proof = verified_json(directory/'origins.json',
                              '7e38044e9b983d3c678a08612d984d8732195105deda381baadbf2d94e0c988b')
        self.assertFalse(proof['acceptance'] or proof['training'] or proof['field_evidence'])
        self.assertEqual(proof['native'], study.PAIR)
        summary = study.summarize(list(proof['records'].values()))
        self.assertEqual(proof['summary'], summary)
        self.assertEqual([summary[k] for k in ('matched', 'left_label', 'origin_by_left',
                         'earlier', 'interrupted', 'first_at_R', 'exclusions')], [59, 42, 41, 15, 2, 12, 9])
        for side, n in [('L', 17), ('R', 28)]:
            self.assertEqual(summary[side]['both'], n)
            self.assertEqual(summary[side]['center'], n)
        self.assertEqual(summary['R']['yolo11n']['transitions']['01'], 4)
        self.assertEqual(summary['R']['yolo11n']['transitions']['10'], 2)
        self.assertEqual(summary['without_corrections_or_repeats']['count'], 95)
        timing = summary['sensitivity']
        self.assertEqual(timing['count'], 120)
        for arm, camera, human in zip(study.spatial.ARMS, [8,17,9,60], [45,67,59,105], strict=True):
            self.assertEqual(timing['arms'][arm]['camera']['hits'], camera)
            self.assertEqual(timing['arms'][arm]['review']['hits'], human)


class SupplementalReview(TestCase):
    def test_supplement_requires_two_measured_directions_and_a_quiet_base(self):
        from scripts.fire_cite_agreement import supplement

        r = dict(temporal=dict(response=False, secondary=.5),
                 smokeynet=dict(response=True, box=[.1, .1, .4, .4]))
        target = [.3, .3, .5, .5]
        self.assertTrue(supplement(r, target))
        for box in [None, [.3,.3,.9,.9], [.8,.2,0,.2]]:
            self.assertFalse(supplement(r, box))
        for s in (None, dict(response=False), dict(response=True, box=None)):
            self.assertFalse(supplement(dict(r, smokeynet=s), target))
        r['temporal']['response'] = True
        self.assertFalse(supplement(r, target))
        r['temporal'].update(response=False, secondary=.499)
        self.assertFalse(supplement(r, target))

    def test_bridge_does_not_reduce_frame_burden_and_primary_cannot_be_lost(self):
        from scripts.fire_cite_agreement import workload

        stamps = [i*60 for i in range(13)]
        base = [i in (3, 7) for i in range(13)]
        both = [i in (1, 3, 5, 7, 10) for i in range(13)]
        self.assertEqual(workload(stamps, base, both), dict(
            seconds=540, old=2, added=2, segments_before=2, segments_after=2, separate=1))
        with self.assertRaises(ValueError):
            workload(stamps, both, base)

    @skipUnless(getenv('GA_CITE_NATIVE') and getenv('GA_CITE_ROOT'), 'Supplemental replay required')
    def test_prior_and_new_signals_on_identical_exposure(self):
        from scripts import fire_cite_agreement as rule

        proof = rule.compare(Path(getenv('GA_CITE_ROOT')), Path(getenv('GA_CITE_NATIVE')),
                             '211dd0e642e712bac53097b0134a90f51a90ed151325045d7c94c8c071f5f78a')
        self.assertFalse(rule.POLICY['field_evidence'] or rule.POLICY['acceptance'])
        self.assertEqual(proof['camera']['new'], dict(hit=17, prior=3, no_prior=14))
        self.assertEqual(proof['before']['timed_aligned'], 10)
        self.assertEqual(proof['after']['timed_aligned'], 13)
        self.assertEqual(proof['negative'], dict(seconds=50820, old=43, added=2,
                         segments_before=4, segments_after=5, separate=1, affected=2))

"""Separate observed hits from retrospective location and size diagnostics."""
from collections import Counter
from importlib.util import find_spec
import os
from pathlib import Path
import unittest

READY = all(find_spec(k) for k in ('numpy','torch','cv2','PIL'))
if READY:
    from scripts import fire_plume_coverage as audit
    from scripts import fire_plume_metrics as metrics, fire_plume_review as review
    from scripts.fire_onset import read, fingerprint

TARGET = [.25,.25,.75,.75]
OFF = [0.,0.,.1,.1]
POLICY = dict(method='joint',cutoff=5.,scale=1.)


def peak(box,value):
    return dict(box=box,joint=value)


@unittest.skipUnless(READY, 'Needs the camera model environment')
class ProposalTests(unittest.TestCase):
    def check(self, peaks, category, candidate=None, detector=(), base=None):
        result = audit.coverage([TARGET],base,candidate,peaks,detector,POLICY)
        self.assertEqual(result['category'],category)
        return result

    def test_threshold_rank_and_scale_are_separate(self):
        self.check([peak(TARGET,6.)],'observed',TARGET)
        self.check([peak(TARGET,5.)],'without_cutoff')
        self.check([peak(OFF,8.),peak(TARGET,6.)],'reranked',audit.trial.fit.extent(OFF,1.))
        self.check([peak([.375,.375,.625,.625],4.)],'other_extents')
        self.check([peak([.49,.49,.51,.51],1.)],'center')
        with self.assertRaisesRegex(ValueError,'frozen'):
            self.check([peak(TARGET,5.)],'observed',TARGET)

    def test_no_motion_and_base_priority(self):
        self.check([],'outside')
        self.check([],'detector',detector=[(.001,TARGET)])
        self.check([],'observed',base=TARGET)
        result = self.check([peak(TARGET,6.)],'other_extents',TARGET,base=OFF)
        self.assertTrue(result['base_blocked'])
        self.assertFalse(result['checks']['reranked'])

    def test_multiple_frames_of_one_group_cannot_inflate_the_denominator(self):
        result = audit.summarize([dict(group='a',category='observed'),
                                  dict(group='a',category='outside'),
                                  dict(group='b',category='center')])
        self.assertEqual((result['frames'],result['groups']),(3,2))
        self.assertEqual(result['by_group'],dict(observed=1,center=1))

    @unittest.skipUnless(os.getenv('GA_FIRE_PLUME_ROOT'),'Needs sealed camera archives')
    def test_actual_replay_reproduces_the_assessment_and_local_gallery(self):
        root = Path(os.environ['GA_FIRE_PLUME_ROOT']).resolve()
        folder = root/'机位时序响应'
        report = read(folder/'assessment.json',review.ASSESSMENT)
        replay = read(folder/'predictions.json',report['predictions'])
        self.assertEqual(report['stats'],replay['stats'])
        self.assertEqual(report['evaluator'],fingerprint(Path(metrics.__file__).read_bytes()))
        self.assertEqual(report['metrics'],metrics.score(root,replay['predictions']))
        result = audit.inspect(root,folder)
        self.assertEqual(result,read(folder/'coverage.json'))
        self.assertEqual(result['totals']['all']['by_group'],
                         dict(observed=3,without_cutoff=3,other_extents=6,detector=4,center=8,outside=4))
        self.assertEqual(Counter(r['kind'] for r in review.cases(root,folder)),
                         dict(control=28,before=7,hit=4,offset=8,miss=37))

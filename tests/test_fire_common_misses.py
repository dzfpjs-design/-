from importlib.util import find_spec
import json
import os
from pathlib import Path
from unittest import TestCase, skipUnless

ML = all(find_spec(k) is not None for k in ('cv2','numpy','torch','PIL'))
if ML:
    from scripts import fire_common_misses as audit

BOX = [.1,.1,.4,.4]
TOUCH = [.36,.36,.48,.48]
OFF = [.6,.2,.8,.5]


def sample(key,t):
    return dict(group='cam',key=key,seconds=t,stamp=20+t,truth=[BOX],
                signals=dict.fromkeys(audit.POLICIES))


@skipUnless(ML,'Needs vision runtime')
class CommonMissTests(TestCase):
    def test_group_hits_once_and_strict_clock_preserves_unknown(self):
        a,b,c = sample('a',0),sample('b',60),sample('c',60)
        a['signals']['sensitive'] = OFF
        b['signals']['paired'] = BOX
        b['signals']['dense'] = BOX
        c['group'] = 'other'
        c['signals']['paired'] = TOUCH
        summary = audit.summarize([b,c,a])
        self.assertEqual(summary['counts'],dict(hit=1,overlap=1))
        self.assertEqual(summary['strict'],dict(elsewhere=1,no_earlier_label=1))
        self.assertEqual(summary['models']['base'],dict(silent=2))
        self.assertEqual(summary['models']['dense'],dict(silent=1,hit=1))

    def test_empty_ground_truth_or_invalid_geometry_not_silent(self):
        self.assertEqual(audit.state(BOX,[OFF,BOX]),'hit')
        for box,truth in (([],[BOX]),(None,[]),(None,[None]),(BOX,[[.1,.2,.1,.4]])):
            with self.assertRaises(ValueError):
                audit.state(box,truth)

    def test_repeated_mixed_or_different_capture_rejected(self):
        a,b=sample('a',0),sample('b',60)
        for bad in (dict(b,key='a'),dict(b,stamp=99),dict(b,signals={}),
                    dict(b,seconds=61,stamp=81),dict(a,key='b')):
            with self.assertRaises(ValueError):
                audit.summarize([a,bad])
        first = dict(a,base=BOX,temporal=OFF,verified=BOX,paired=BOX)
        for changed in (dict(stamp=24),dict(base=OFF),dict(truth=[TOUCH])):
            with self.assertRaisesRegex(ValueError,'drift'):
                audit.align(first,dict(first,**changed),dict(key='a'),{},.5)
        with self.assertRaisesRegex(ValueError,'drift'):
            audit.align(first,first,dict(key='b'),{},.5)
        self.assertEqual(audit.align(first,first,dict(key='a',score=.45,box=OFF),{},.5),
                         dict.fromkeys(audit.POLICIES,BOX)|dict(sensitive=None))

    @skipUnless(os.getenv('GA_FIRE_RESEARCH'),'Needs archived detections and frames')
    def test_real_pairs(self):
        root=Path(os.environ['GA_FIRE_RESEARCH']).resolve()
        expected=json.loads(audit.dense.maps.checked(root/'高敏烟雾/first-minute.json',
            '9d4c9cfa5acbf677f3ff1fac6509d30649f4a9cad0080093bc2db91c05881616'))
        result=audit.run(root)
        self.assertEqual(result,expected)
        self.assertEqual(result['counts'],dict(hit=10,silent=13,overlap=4,elsewhere=1))
        self.assertEqual(result['strict']['no_earlier_label'],4)
        self.assertEqual(result['frames'],49)
        self.assertTrue(all(f['previous']['ago']>0 for g in result['groups'] for f in g['frames']))
        self.assertEqual(audit.fire_common_view.render(result),
                         (root/'高敏烟雾/首分钟共同漏检核对.html').read_text())

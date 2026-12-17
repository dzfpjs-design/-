"""Paired camera exposure accounting and optional sealed private replay audit."""
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from scripts import fire_clip_probe as probe


def references():
    old = [dict(frame=i*8, at=i*.5, sha=str(i), alarm=(s >= .5), primary=s, secondary=.68)
           for i,s in enumerate((.2,.5,.7,.04))]
    measured = [dict(frame=o['frame'], at=o['at'], sha=o['sha'], score=s, box=[.1,.2,.7,.8])
                for o,s in zip(old,(.5,.49,.75,.001))]
    return old, measured


class PairedScale(TestCase):
    def test_union_never_counts_same_frame_twice_or_auxiliary_alone(self):
        report = probe.stats(*references())
        self.assertEqual([report[k] for k in ('primary','auxiliary','half','new','combined')],
                         [2,4,2,1,3])
        self.assertEqual((report['peak_time'], report['peak']), (1.,.75))

    def test_identity_time_order_and_scores_must_match(self):
        old, measured = references()
        for change in (dict(frame=10), dict(sha='other'), dict(at=.1), dict(score=-.01),
                       dict(score=float('nan')), dict(score=1.1)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                probe.stats(old,[{**measured[0],**change},*measured[1:]])
        for invalid in (measured[:-1],list(reversed(measured))):
            with self.assertRaises(ValueError):
                probe.stats(old,invalid)
        with self.assertRaises(ValueError):
            probe.stats([{**old[0],'alarm':True},*old[1:]],measured)

    def test_rejects_swapped_plan_and_unsealed_exposure_ledger(self):
        with TemporaryDirectory() as d:
            root = Path(d).resolve()
            (root/'manifest.json').write_text('[{"file":"movie.avi","sha256":"clip"}]')
            (root/'plan.json').write_text('original')
            (root/'clip.json').write_text('{"key":"clip","plan":"different","rows":[]}')
            manifest = sha256((root/'manifest.json').read_bytes()).hexdigest()
            plan = sha256(b'original').hexdigest()
            with patch.multiple(probe,MANIFEST=manifest,PLAN=plan):
                with self.assertRaisesRegex(ValueError,'Unexpected reference'):
                    probe.archive_inputs(root,root)
                (root/'clip.json').write_text(json.dumps(dict(key='clip',plan=plan,rows=[])))
                with self.assertRaisesRegex(ValueError,'ledger'):
                    probe.archive_inputs(root,root)

    def test_checkpoint_cannot_reuse_different_scale_or_modified_responses(self):
        # The archive guards must work on dependency-free test runners too.
        import sys
        from types import SimpleNamespace
        with TemporaryDirectory() as d, patch.dict(sys.modules, {
                'cv2':SimpleNamespace(),'PIL':SimpleNamespace(Image=None),
                'generic_agents.smoke_detector':SimpleNamespace(_decode=None)}):
            root = Path(d).resolve()
            old, rows = references()
            video = root/'movie.avi'
            video.write_bytes(b'clip')
            key = sha256(b'clip').hexdigest()
            target = root/(key+'.json')
            digest = probe.save(target,dict(recipe='scale',key=key,rows=rows))
            target.with_suffix('.sha').write_text(digest)
            args = dict(sha256=key),video,old,root
            self.assertEqual(probe.probe(*args,'scale'),probe.stats(old,rows))
            with self.assertRaisesRegex(ValueError,'checkpoint'):
                probe.probe(*args,'different')
            target.write_bytes(b'{}')
            with self.assertRaisesRegex(ValueError,'archive'):
                probe.probe(*args,'scale')

    @skipUnless(os.getenv('GA_FIRE_CLIPS'), 'Requires the sealed private clip archive')
    def test_complete_private_probe(self):
        root = Path(os.environ['GA_FIRE_CLIPS']).resolve()
        dest = root/'漏检分析'/'半尺度'
        plan = sha256((dest/'plan.json').read_bytes()).hexdigest()
        report = json.loads(probe.checked(dest/'result.json',
            'bc470e2304b2f0e433a7aab1050e0ca2d18b5382c5ed146ba466828bbd801a78'))
        self.assertEqual(len(report),22)
        for entry, path, old in probe.archive_inputs(root/'FIRESENSE', root/'视频响应'):
            key=entry['sha256']
            probe.checked(path,key)
            target=dest/(key+'.json')
            data=json.loads(probe.checked(target,target.with_suffix('.sha').read_text()))
            self.assertEqual((data['key'],data['recipe']),(key,plan))
            self.assertEqual(probe.stats(old,data['rows']),report[entry['file']])
        for group, expected in [('neg',(583,0,122,0,0)),('pos',(1006,380,341,434,513))]:
            parts=[val for name,val in report.items() if name.startswith(group+'/')]
            self.assertEqual(tuple(sum(p[k] for p in parts)
                for k in ('samples','primary','auxiliary','half','combined')),expected)

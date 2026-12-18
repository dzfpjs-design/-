"""No registration, credentials or live workspace. Use the sealed archive only by opt-in."""
from importlib.util import find_spec
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

READY = all(find_spec(name) for name in ('numpy', 'cv2', 'torch', 'PIL'))
if READY:
    import numpy as np
    from scripts import fire_scene_extent as extent, fire_scene_review as review
    from scripts.fire_onset import read, fingerprint
    replay, transfer = extent.replay, extent.transfer
    rank, archive = replay.rank, transfer.archive
    memory = archive.memory


@unittest.skipUnless(READY, 'Needs local specialist runtime')
class SceneTests(unittest.TestCase):
    def setUp(self):
        self.image = np.random.default_rng(5).integers(10, 135, (256, memory.WIDTH), dtype=np.uint8)
        self.scene = memory.Scene()

    def observe(self, index, *, stream='a', key=None, image=None):
        return self.scene.observe(stream, 60*index, key or str(index),
                                  self.image if image is None else image)

    def test_new_detail_recovered_without_single_image_detection(self):
        # Fixed texture and a whole-image change of brightness should not create a localized spot.
        for j in range(6):
            self.assertFalse(self.observe(j, image=self.image+j)['peaks'])
        new = self.image.copy()
        new[124:132, 252:260] += 70
        result = self.observe(6, image=new)
        self.assertEqual(result['state'], 'ready')
        self.assertEqual(result['refs'], [str(i) for i in reversed(range(6))])
        np.testing.assert_allclose(result['peaks'][0]['center'], [.5, .5], atol=.02)

    def test_duplicate_pixels_gap_reverse_camera_and_resolution_clear_previous_view(self):
        for args in (dict(key='3'), dict(stream='b'), dict(image=self.image[:200]), {}):
            for j in range(6):
                self.observe(j)
            result = self.observe(6 if args else 5, **args)
            self.assertEqual(result['state'], 'warmup')
            self.assertFalse(result['refs'] or result['peaks'])
        for j in range(6, 14):
            self.observe(j)
        self.assertEqual(self.observe(18)['state'], 'warmup')

    def test_rejected_registration_never_skips_a_frame_to_borrow_older_support(self):
        for i in range(5):
            self.observe(i)
        with patch.object(memory, 'displacement', side_effect=[np.zeros(2), None]):
            trial = self.observe(5)
        self.assertEqual(trial['refs'], ['4'])
        self.assertEqual(trial['state'], 'unstable')
        self.assertFalse(trial['peaks'])

    def test_replay_block_overlap_matches_uninterrupted_observation(self):
        for i in range(16):
            self.observe(i)
        new = self.image.copy()
        new[10:25, 100:115] += 45
        before = self.observe(16, image=new)
        self.scene = memory.Scene()
        for i in range(4, 16):
            self.observe(i)
        self.assertEqual(before, self.observe(16, image=new))
        self.assertEqual(len(before['refs']), 12)

    def test_weak_score_does_not_modify_an_existing_warning_or_seed_a_new_one(self):
        models = {m: dict(calibration=dict(thresholds={'primary': dict(cutoff=.5)})) for m in rank.METHODS}
        guess = dict(score=.5, center=[.3,.4], box=[.2,.3,.4,.5])
        output = replay.apply(dict(joint=guess, motion=None), models, (.2,.2))
        self.assertFalse(any(output.values()))
        self.assertIsNone(extent.extent(None, [[1., guess['box']]]))
        other = [.55,.2,.65,.3]
        self.assertEqual(extent.extent(other, [[1., guess['box']]]), other)
        small = [.29,.39,.34,.42]
        self.assertEqual(extent.extent(guess['box'], [[.9,other],[.01,small]]), small)
        self.assertFalse(any(rank.association(guess['center'], [[.95, other]])))

    def test_date_exposure_and_duplicate_digest_isolation(self):
        row = dict(group='20250101_fire_cam', stamp=5, digest='a')
        fresh = dict(group='20250102_new_cam', stamp=9, digest='b')
        transfer.independent([row], [fresh])
        for change in (dict(group='20250101_other_else'), dict(stamp=5), dict(digest='a')):
            with self.assertRaisesRegex(ValueError, 'overlapping'):
                transfer.independent([row], [{**fresh, **change}])

    def test_archive_rejects_modified_original(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root/'f.jpg').write_bytes(b'replaced')
            with self.assertRaisesRegex(ValueError, 'Mismatched'):
                archive.frame(root, dict(file='f.jpg', digest=fingerprint(b'original')))


@unittest.skipUnless(READY and os.getenv('GA_FIRE_SCENE_ROOT'), 'Needs sealed local camera archive')
class SceneArchive(unittest.TestCase):
    def test_model_reports_and_evidence_are_reproducible(self):
        root = Path(os.environ['GA_FIRE_SCENE_ROOT']).resolve()
        home = root/'小烟羽对位'
        previous = []
        for parts in [('train',), ('valid',), ('ridge',), archive.REPLAY]:
            entries = [r for p in parts for r in archive.clips.dataset(root, p)[1]]
            transfer.independent(entries, previous)
            previous.extend(entries)
        transfer.independent(transfer.photos(root), previous)
        fit = read(home/'model.json', replay.MODEL)
        self.assertEqual(fit['protocol'], rank.protocol())
        for part, digest in ((archive.DEV, rank.DEV_SHA), (archive.REPLAY, replay.RUN)):
            seen = [row['key'] for _, _, row in archive.collect(root, home, part, digest)]
            self.assertEqual(len(set(seen)), 3362 if part == archive.DEV else 12685)
        result = read(home/'evaluation.json', '9d33bf03a2184e15b83598d85dbe7f807e9b578bb3f0f4d1bafcda1a14508beb')
        self.assertEqual(result['input'], extent.ARCHIVE)
        data = read(home/'extent-score.json', review.SCORE)
        self.assertEqual(data['input'], extent.predict(root, home))
        self.assertEqual(review.SCORE, extent.evaluate(root, home, data['input']))
        measured = result['metrics']['combined'][replay.PRIMARY]
        self.assertEqual(measured, data['metrics']['combined']['original'])
        self.assertEqual([measured[k] for k in ('early_hits','strict','prior','new_spans','silent_hits')],
                         [5, 2, 27, 17, 0])
        self.assertEqual(transfer.score(root, home, extent.TRANSFER),
                         'cee6e6eaf3e6de2a5a3394568ec72c7afd452c410ba8002ba34f92aa2a306adf')
        self.assertEqual(fingerprint((home/(review.TITLE+'.html')).read_bytes()), review.publish(root, home))

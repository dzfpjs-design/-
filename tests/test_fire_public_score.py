"""Check isolation, paired decisions, and first-minute accounting. No network or live workspace."""
from importlib.util import find_spec
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import unittest

READY = all(find_spec(k) for k in ('cv2', 'numpy', 'PIL'))
if READY:
    from scripts import fire_public_score as score, fire_public_replay as replay
    from scripts import fire_public_review as review, fire_public_split as split
    from scripts import fire_pyro25_predict as sweep, fire_nemo_archive as nemo
    from scripts.fire_onset import fingerprint, read
    from scripts.fire_pyro25_archive import seal, checked
    from PIL import Image

BOX = [.2, .2, .4, .4]
FAR = [.6, .6, .8, .8]


@unittest.skipUnless(READY, 'Requires image runtime')
class PublicScore(unittest.TestCase):
    @unittest.skipUnless(os.getenv('GA_FIRE_PUBLIC_ARCHIVE'), 'Requires private replay')
    def test_locked_reports_and_recomputed_partitions(self):
        folder = Path(os.environ['GA_FIRE_PUBLIC_ARCHIVE']).resolve()
        report = read(folder/'replay.json',
                      '9954a2fe96219f77c8b9b4ae862ed2523edbc8c51188788606e6296091c42e35')
        paired = read(folder/'paired-score.json', report['score'])
        rows = paired['rows']
        flags = [r['flags'] for r in rows]
        split.partition(folder, rows)
        self.assertEqual(flags, [r['flags'] for r in rows])
        nemo_rows = [r for r in rows if r['provider']=='nemo' and not r['flags']]
        pyro_rows = [r for r in rows if r['provider']!='nemo' and not r['flags']]
        for name, cases in [('pyro', pyro_rows), ('nemo', nemo_rows)]:
            self.assertEqual(score.summarize(cases), paired['subsets'][name]['screened'])
            self.assertEqual(replay.audit(cases), report[name])
        conservative = [r for r in nemo_rows if r['group']!=replay.UNCERTAIN]
        self.assertEqual(replay.audit(conservative), report['conservative'])
        night = [r for r in pyro_rows if r['group']==replay.NIGHT]
        self.assertEqual(len(night), 4)
        self.assertEqual(replay.audit([r for r in pyro_rows if r not in night])['methods']
                         ['supported']['new_groups'], [])
        if find_spec('onnxruntime') and find_spec('torch'):
            data = [replay.restore(folder.parent, folder/sub, pin, i==1, verify_images=False)
                    for i,(sub,pin) in enumerate(zip(('干扰', '首分钟'), report['locks'], strict=True))]
            measures = replay.measure(*data, replay.minute.prefix(folder.parent))
            self.assertEqual(measures, {k: report[k] for k in measures})

    def test_source_must_match_original_object(self):
        data = b'xyz'
        item = dict(size=3, lfs=dict(sha256=fingerprint(data)))
        self.assertEqual(checked(data, item), data)
        with self.assertRaises(ValueError):
            checked(b'xyx', item)
        with self.assertRaises(ValueError):
            checked(b'', dict(size=0, blobId='0'*40))

    def test_rejects_partial_and_duplicated_inventory(self):
        with TemporaryDirectory() as base:
            folder = Path(base)
            seal(folder/'kaggle-v1-files.json', dict(datasetFiles=[dict(name='abc', totalBytes=1)]*200,
                                                      nextPageToken='page'))
            with self.assertRaisesRegex(ValueError, 'Duplicate'):
                nemo.prepare(folder, folder)
            self.assertFalse((folder/'v1-files-joined.json').exists())

    def test_yolo_rounding_empty_and_missing_are_distinct(self):
        boxes = score.yolo('0 .9 .4 .200001 .2')
        self.assertEqual(boxes[0]['box'][2], 1.)
        self.assertEqual(score.match((.7, BOX), None), 'unscored')
        self.assertEqual(score.match((.7, BOX), score.yolo('')), 'empty')
        for text in ('1 .5 .5 .1 .1', '0 .9 .4 .22 .2', '0 inf 0 .2 .2', '0 .3 .4 nan .2',
                     '0 .3 .1 .1 0', '0 .1 .2 .3'):
            with self.assertRaises(ValueError):
                score.yolo(text)

    def test_coco_rejects_unknown_or_duplicate_references(self):
        ann = dict(id=1, image_id=0, category_id=1, iscrowd=0, bbox=[10, 20, 30, 40])
        raw = dict(categories=[dict(id=k, name=v) for k,v in score.DENSITY.items()],
                   images=[dict(id=0, file_name='a', width=100, height=100)], annotations=[ann])
        sizes = {'val_images/a':[100,100]}
        actual = score.coco(raw, sizes)['val_images/a']
        self.assertEqual(actual, [dict(box=[.1, .2, .4, .6], density='low')])
        with self.assertRaises(ValueError):
            score.coco(raw, {'val_images/a':[200, 100]})
        for items in ([ann, ann], [dict(ann, image_id=2)], [dict(ann, category_id=7)],
                      [dict(ann, bbox=[10, 10, 100, 50])]):
            with self.assertRaises(ValueError):
                score.coco(dict(raw, annotations=items), sizes)

    def test_one_prediction_cannot_recover_two_labels(self):
        labels = [dict(box=BOX), dict(box=BOX)]
        self.assertEqual(score.match((.5, BOX), labels), 0)
        self.assertEqual(score.match((.49999, BOX), labels), 'silent')
        self.assertEqual(score.match((.7, FAR), labels), 'off_target')
        self.assertTrue(score.small([240, 240], labels[0]))
        self.assertFalse(score.small([480, 240], labels[0]))
        self.assertEqual(review.kind([BOX], None, FAR), 'different')
        self.assertEqual(review.kind([BOX], None, BOX), 'added')

    def test_crop_boundary_and_agreement_preserve_primary(self):
        self.assertEqual(sweep.windows(1280, 720), [0, 280, 560])
        self.assertIsNone(sweep.position([0, .1, .4, .8], 280, 1280, 720))
        self.assertEqual(sweep.position([0, .1, .4, .8], 0, 1280, 720)[0], 0)
        self.assertEqual(sweep.agree((.5,FAR), (.99,BOX), [(.8,BOX)]), (.5,FAR))
        self.assertEqual(sweep.agree((0,None), (.5,BOX), [(.2,BOX)]), (.5,BOX))
        for hint in ((.19,BOX), (.7,FAR), (0,None)):
            self.assertEqual(sweep.agree((0,None), (.5,BOX), [hint]), (0,None))

    def test_audit_removes_self_endorsement_and_groups_repeated_hits(self):
        scores = dict(primary=(0,None), secondary=(0,None), sensitive=(0,None),
                      windows=(.8,BOX), raccoon=(.8,BOX), supported=(.8,BOX))
        self.assertEqual(replay.decision(scores, replay.EXTRA), (0,None))
        row = dict(wire=dict(scores=scores), labels=[dict(box=BOX)], group='one',
                   outcomes=dict(wire=dict(primary='silent')))
        out = replay.audit([row, row])['methods']
        self.assertEqual(out['supported']['hits'], 2)
        self.assertEqual(out['supported']['new_groups'], ['one'])
        self.assertEqual(out[replay.EXTRA]['hits'], 0)
        self.assertEqual(replay.decision(dict(scores, sensitive=(.2, BOX)), replay.EXTRA), (.8, BOX))

    def test_partition_blocks_twins_and_whole_groups(self):
        def row(name, key):
            return dict(file=name, digest=key, jpeg=key, pixels=key)
        rows = [row('val_images/A_11_55_FR-3.jpg', 'a'), row('val_images/A_1155_FR-5.jpg','b'),
                row('val_images/C_FR-2.jpg', 'a'), row('val_images/free_FR-4.jpg', 'c'),
                row('val_images/F_13_FR-2.jpg', 'd'), row('val_images/Long_Incident_FR-2.jpg','e'),
                row('hpwren_c_2024-01-01T11-47-00.jpg','f'), row('awf_c_2024_01_01T12_00_00.jpg','g')]
        train = [dict(rfilename='Pyro25/images/train/awf_b_2024-01-01t10-00-00.jpg')]
        with patch.object(split, 'history', return_value=(set(), {('hpwren','2024-01-01')})), \
                patch.object(split.pyro, 'manifest', return_value=train), \
                patch.object(split, 'nemo_hints', return_value=({'f13'}, {'longincident'})):
            split.partition(Path('/unused'), rows)
        self.assertEqual([r['flags'] for r in rows], [['duplicate'],['related_frame'],['duplicate'],[],
                         ['train_title'],['train_hint'],['previous_date'],['development_date']])

    @unittest.skipUnless(find_spec('torch'), 'Historical event scorer uses the motion runtime')
    def test_prefix_respects_prior_and_exact_deadline(self):
        def obs(group, t, kind='annotated'):
            return dict(group=group, key=group+str(t), kind=kind, t=t,
                        truth=[BOX] if kind=='annotated' else [])
        rows = [obs('a', -1, 'omitted'), obs('a', 0), obs('b', 60), obs('c', 59)]
        pred = dict(wire=dict(scores={k:(.8, BOX) for k in sweep.MODELS}))
        results = replay.measure({}, {v['key']:pred for v in rows}, rows)
        item = results['methods']['supported']
        self.assertEqual((results['eligible'], item['early_hits'], item['strict_groups']), (3,3,['c']))
        self.assertEqual(item['prior'], 0)
        self.assertEqual(item['unmarked_hints'], 1)

    def test_recover_checkpoint_reject_changed_pixels_and_receipt(self):
        with TemporaryDirectory() as base:
            folder = Path(base).resolve()
            path = folder/'a.jpg'
            Image.new('RGB',(240,180)).save(path)
            sha = fingerprint(path.read_bytes())
            target = folder/'block.json'
            args = folder, target, 'plan', [(path.name,sha,'case')]
            with patch.object(sweep, 'score', return_value={}) as call:
                pin = replay.controls.job(args)
                self.assertEqual(replay.controls.job(args), pin)
                call.assert_called_once()
            self.assertEqual(read(target, pin)['plan'], 'plan')
            original = path.read_bytes()
            path.write_bytes(b'bad')
            with self.assertRaisesRegex(ValueError,'Changed source'):
                replay.controls.job(args)
            path.write_bytes(original)
            target.with_suffix('.receipt').write_text('"invalid"')
            with self.assertRaisesRegex(ValueError,'Input changed'):
                replay.controls.job(args)
            with self.assertRaisesRegex(ValueError,'Outside archive'):
                sweep.original(folder, '../a.jpg', sha)

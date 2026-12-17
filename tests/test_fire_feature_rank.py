"""Decision, clock, replay, integrity and transfer checks for the temporal ranker."""
from importlib.util import find_spec
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

VISION = all(find_spec(k) for k in ('torch','numpy','cv2'))
if VISION:
    import numpy as np
    import torch
    from scripts import fire_feature_maps as maps, fire_feature_predict as policy
    from scripts import fire_feature_rank as rank, fire_feature_contrast as pool
    from scripts import fire_feature_local as local, fire_feature_audit as audit
    from scripts import fire_feature_transfer as transfer


def sample(i, **fields):
    return dict(dict(group='20250101_A_C',site='A',size=[1280,720],digest=str(i),stamp=i),**fields)


@skipUnless(VISION,'Requires the local training environment')
class SmokeRank(TestCase):
    def test_no_other_view_changed_size_or_repeat(self):
        seq=[sample(i) for i in (0,150,270,330)]
        self.assertEqual(pool.describe(seq)[-1]['refs'],['270','150','0'])
        for change in (dict(size=[720,1280]),dict(site='B'),dict(group='20250101_A_D'),
                       dict(digest='330'),dict(digest='270')):
            self.assertEqual(pool.describe([seq[0],dict(seq[1],**change),*seq[2:]])[-1]['refs'],[])
        self.assertEqual(pool.describe(seq+[sample(355)])[:4],pool.describe(seq))

    def test_absent_history_cannot_be_filled_with_a_future_frame(self):
        seq=[sample(i) for i in (0,150,270,330)]
        correct={'330':{'temporal':{'score':1}}}
        self.assertEqual([bool(r['output']) for r in policy.package(seq,correct)],[False]*3+[True])
        for data in ({},dict(correct,unlisted=True),{'0':correct['330']}):
            with self.assertRaises(ValueError):
                policy.package(seq,data)

    def test_low_logit_still_proposed_on_embedding_change(self):
        foreground=np.zeros((5+maps.KEEP,maps.COUNT),np.float32)
        foreground[:4]=np.float32([[340],[750],[90],[50]])
        foreground[4]=-20
        foreground[4,-1]=-40
        previous=foreground.copy()
        foreground[5:,-1]=2.
        x,y=pool.select(foreground,[previous]*3,[0,280,1280,720])
        self.assertTrue(np.any(x[:,16]==-40))
        self.assertEqual(y.shape,(pool.PICKS*3,4))
        self.assertTrue(((y>=0)&(y<=1)).all())
        with self.assertRaises(ValueError):
            pool.select(foreground,[previous]*2,[0,280,1280,720])

    def test_cross_scale_neighbors_are_not_mixed(self):
        logits=np.zeros(maps.COUNT,np.float32)
        logits[159]=7
        logits[160**2]=12
        expanded=pool.spatial(logits)
        self.assertEqual((expanded[158],expanded[160],expanded[160**2-1],expanded[160**2+1]),(7,0,0,12))

    def test_vote_excludes_disjoint_boxes_and_clamps(self):
        coords=torch.tensor([[[0.,0.,.2,.2],[.1,.05,.22,.2],[.65,.65,.95,.95]]])
        scores=torch.tensor([[3.,2.,2.]])
        top,mean,spread=policy.combine(scores,coords)
        self.assertTrue(torch.equal(top,coords[:,0]))
        self.assertTrue((mean<.23).all() and (spread>=0).all())
        self.assertEqual(float(spread[0,0]),0.)
        self.assertTrue(torch.allclose(rank.decode(coords,rank.encode(coords,coords)),coords))

    def test_known_day_overlap_denies_training(self):
        def read(_root, part):
            return [sample(0,site='bl' if part=='valid' else 'other',digest=part)]
        with patch.object(maps,'manifest',read), self.assertRaisesRegex(ValueError,'split'):
            rank.boundaries(None)
        with self.assertRaisesRegex(ValueError,'Disallowed'):
            rank.dataset(None,None,'timeline')

    def test_missing_history_or_unstable_registration_never_erases_alert(self):
        alert=[.2,.2,.5,.5]
        for value in (None,-4.,-2.,0.,3.,float('nan')):
            for mode in local.RULES:
                self.assertEqual(local.decide(alert,None,value,mode),alert)
        self.assertIsNone(local.decide(None,alert,None,'brighter'))
        self.assertIsNone(local.decide(None,alert,-4,'brighter'))
        self.assertEqual(local.decide(None,alert,3,'brighter'),alert)
        self.assertEqual(local.decide(None,alert,-4,'either'),alert)

    def test_interrupted_write_resumes_and_rejects_corruption(self):
        with TemporaryDirectory() as tmp:
            p=Path(tmp)/'part.npy'
            self.assertEqual(maps.store(p,b'old'),maps.store(p,b'old'))
            with self.assertRaises(ValueError):
                maps.store(p,b'new')
            self.assertEqual(p.read_bytes(),b'old')
            with self.assertRaises(ValueError):
                maps.checked(p,maps.digest(b'new'))


@skipUnless(VISION and os.getenv('GA_FIRE_RESEARCH'),'Needs frozen archives and local training environment')
class FrozenRank(TestCase):
    def setUp(self):
        self.root=Path(os.environ['GA_FIRE_RESEARCH'])
        self.folder=self.root/'时序特征定位'

    def test_restart_and_scoring_in_a_different_batch(self):
        # Load only the published experiment weights and verify inference independent of batch packing.
        nets=policy.ensemble(self.folder)
        recorded=audit.screens(self.folder)
        samples=pool.load(self.root,self.folder,'extra')
        batch=[next(samples) for _ in range(9)]
        results=policy.score_all(batch,nets)
        for key, predictions in results.items():
            for mode,data in predictions.items():
                archived=recorded['extra'][key]['output'][mode]
                self.assertAlmostEqual(archived['score'],data['score'],places=4)
                self.assertTrue(np.allclose(archived['spread'],data['spread'],atol=1.e-5))
        with TemporaryDirectory() as tmp:
            bad=Path(tmp)/'corrupt.pt'
            bad.write_bytes((self.folder/'rank/temporal.pt').read_bytes()[:-100])
            with self.assertRaisesRegex(ValueError,'Mismatched'):
                rank.reload_model(bad,policy.WEIGHTS['temporal'])

    def test_recount_prior_and_first_minute(self):
        check=json.loads(maps.checked(self.folder/'audit.json',local.GALLERY))
        rows=check['rows']
        result=audit.measure([dict(r,reported=r['base'] or r['temporal']) for r in rows])
        self.assertEqual([result[k] for k in ('early_views','weak','weak_hits','weak_strict',
                            'early_hits','early_no_prior','daily_hints','spans')],[28,22,4,1,5,1,770,102])
        self.assertEqual(result['times'],[0,0,60,60,60])

    def test_drop_corrupt_frozen_data(self):
        with TemporaryDirectory() as temp:
            file=Path(temp)/'replay/frozen.json'
            file.parent.mkdir()
            file.write_bytes((self.folder/'replay/frozen.json').read_bytes()+b' ')
            with self.assertRaisesRegex(ValueError,'Mismatched'):
                audit.screens(Path(temp))

    def test_ferion_and_brison_and_missing_chilean_history(self):
        rows=transfer.inputs(self.root/'新时序盲样')
        self.assertEqual(len(rows),70)
        sealed=json.loads(maps.checked(self.folder/'external/predictions.json',local.EXTERNAL))['rows']
        available={x['key'] for x in sealed if x['refs']}
        self.assertEqual(len(available),18)
        self.assertTrue(all(x['digest'] not in available for x in rows if 'gupo' in x['site']))
        for g in pool.partition(rows):
            self.assertEqual({x['key'] for x in pool.describe(g) if x['refs']},
                             {x['digest'] for x in g}&available)

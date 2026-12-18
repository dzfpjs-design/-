"""Causal plume scoring, pixel provenance and development-only model export."""
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

READY = all(find_spec(k) for k in ('numpy','torch','cv2','PIL'))
if READY:
    import numpy as np
    from scripts import fire_plume_calibrate as fit, fire_plume_local as local
    from scripts import fire_plume_maps as maps, fire_plume_trial as trial
    from scripts.fire_onset import fingerprint, read


def row(stamp, group='north', size=(160,128)):
    return dict(group=group, stamp=stamp, size=size, digest=f'{stamp:064x}')


def heat(value):
    result = np.zeros((5,32,40), np.float32)
    result[0] = -8
    result[0,10,10] = value
    return result


BOX = [6.5/40, 6.5/32, 14.5/40, 14.5/32]
FAR = [.8,.8,.9,.9]


@unittest.skipUnless(READY,'Requires the local vision environment')
class LocalScoring(unittest.TestCase):
    def history(self):
        state = local.Background()
        for n, v in enumerate((1,3,5,11)):
            state.step(row(n*60), heat(v), [(v/12,BOX)])
        return state

    def test_nearest_frame_is_not_its_own_background(self):
        state = self.history()
        best = state.step(row(240),heat(6),[(.3,BOX)])[0]
        self.assertEqual(best['box'], BOX)
        features = best['features']
        # The previous minute has peak 11. History uses the second largest of 1,3,5.
        self.assertEqual(features[7:12], [6-3,6-3,6-11,11-3,1])
        self.assertEqual(features[12:16], [.3,1.,11/12,3/12])
        with self.assertRaises(ValueError):
            state.step(row(180),heat(20),[])

    def test_cold_after_gap_camera_switch_resize_or_bad_read(self):
        for current in (row(331),row(209),row(240,'south'),row(240,size=(128,160))):
            with self.subTest(current=current):
                observed = self.history().step(current,heat(6),[])
                self.assertEqual(observed,local.Background().step(current,heat(6),[]))
        state = self.history()
        self.assertEqual(state.step(row(240),None,[]),[])
        for i in range(5):
            candidate = state.step(row(300+60*i),heat(6),[])[0]
            self.assertEqual(candidate['features'][11],float(i==4))
            self.assertEqual(candidate['features'][15],0.)

    def test_remote_detection_cannot_increase_score_or_set_extent(self):
        def best(detections):
            return local.Background().step(row(0), heat(2), detections)[0]
        self.assertEqual(best([(1.,FAR)]),best([]))
        self.assertEqual(best([(1.,FAR),(.1,BOX)]), best([(.1,BOX)]))
        self.assertGreater(best([(.1,BOX)])['joint'],best([])['joint'])

    def test_invalid_response_is_never_scored(self):
        for matrix in (heat(0)[:4],heat(np.nan),heat(np.inf)):
            with self.assertRaises(ValueError):
                local.Background().step(row(0),matrix,[])


@unittest.skipUnless(READY,'Requires the local vision environment')
class FrozenFrames(unittest.TestCase):
    def test_recovery_never_reads_future_frame_or_crosses_view_or_gap(self):
        rows = [row(60*i) for i in range(8)]
        keys = [r['digest'] for r in rows]
        data = np.arange(12,dtype=np.uint8)
        entry = dict(key=keys[5],refs=keys[:5],sha=fingerprint(data.tobytes()))
        with TemporaryDirectory() as d, patch.object(maps.clips.source,'image') as image, \
                patch.object(maps.clips,'encode',return_value=data):
            base = Path(d)
            gap = [*rows[:4],row(360),row(420)]
            future = [*rows[:4],rows[6],rows[5]]
            switch = [*rows[:2],row(120,'south'),*rows[3:6]]
            for frames in (gap,future,switch):
                invalid = dict(entry,key=frames[-1]['digest'],refs=[r['digest'] for r in frames[:-1]])
                with self.assertRaises(ValueError):
                    maps.reader(base,base,frames)(invalid)
            image.assert_not_called()
            reader = maps.reader(base,base,rows)
            np.testing.assert_array_equal(reader(entry),data)
            self.assertEqual([call.args[1]['digest'] for call in image.call_args_list], keys[:6])
            with self.assertRaises(ValueError):
                reader(dict(entry,sha='0'*64))

    def test_response_order_and_extent(self):
        batch = [dict(key='a',state='ok'),dict(key='b',state='missing'),dict(key='c',state='ok')]
        metadata = dict(keys=['a','c'])
        values = np.zeros((2,*maps.SHAPE), dtype=maps.DTYPE)
        maps.check(batch,metadata,values.tobytes())
        with self.assertRaises(ValueError):
            maps.check(batch,dict(keys=['c','a']),values.tobytes())
        with self.assertRaises(ValueError):
            maps.check(batch,metadata,values[:1].tobytes())
        values[-1,-1,-1,-1] = np.nan
        with self.assertRaises(ValueError):
            maps.check(batch,metadata,values.tobytes())

    def test_changed_response_file_fails_before_ranking(self):
        with TemporaryDirectory() as d:
            root = Path(d)
            dest = root/'response'
            seal = maps.clips.maps.seal
            frame = row(60)
            entry = dict(key=frame['digest'],state='ok')
            sig = seal(root/maps.clips.HOME/'ridge/index.json',dict(rows=[entry]))
            plan = seal(dest/'plan.json',dict(code=fingerprint(Path(maps.__file__).read_bytes()),
                                              source=dict(ridge=sig)))
            file = dest/'ridge/00000.bin'
            raw = np.zeros(maps.SHAPE,dtype=maps.DTYPE).tobytes()
            data = maps.clips.maps.store(file,raw)
            pin = seal(file.with_suffix('.json'),dict(plan=plan,part='ridge',start=0,
                                                     keys=[entry['key']],data=data))
            index = seal(dest/'ridge/index.json',dict(plan=plan,hashes=[pin]))
            with patch.object(maps.clips,'read',return_value=([frame],[entry])):
                self.assertEqual(len(list(maps.load(root,dest,'ridge',plan,index))),1)
                file.write_bytes(b'X'+raw[1:])
                with self.assertRaises(ValueError):
                    list(maps.load(root,dest,'ridge',plan,index))


@unittest.skipUnless(READY,'Requires the local vision environment')
class CandidateScoring(unittest.TestCase):
    def test_strict_cutoff_and_no_implicit_detection(self):
        self.assertEqual(fit.threshold([5,4,2],[6,3,1],1),4)
        self.assertEqual(fit.threshold([5,4,2],[6,3,1],0),6)
        settings = {trial.PRIMARY:dict(method='joint',cutoff=4,scale=1)}
        at = dict(joint=4,box=BOX,pair=FAR)
        for peak in (at,None):
            self.assertTrue(all(v is None for v in trial.predict({'joint':peak},settings).values()))
        sent = trial.predict({'joint':dict(at,joint=4.01)},settings)
        self.assertEqual(sent['joint_original_extent'],BOX)
        self.assertEqual(sent['joint_detector_extent'],FAR)
        with self.assertRaises(ValueError):
            fit.threshold([1],[2,3],1)

    def test_replay_samples_and_changed_calibration_excluded(self):
        with TemporaryDirectory() as d:
            root = Path(d)
            with self.assertRaises(ValueError):
                list(fit.data(root,root,'fresh'))
            (root/'calibration.json').write_text('{}')
            with self.assertRaises(ValueError):
                trial.setup(root,root)

    @unittest.skipUnless(find_spec('sklearn'),'Requires scikit-learn in the local model environment')
    def test_numeric_export_matches_fitted_classifier_on_unseen_inputs(self):
        from sklearn.ensemble import ExtraTreesClassifier
        rng = np.random.default_rng(82)
        X = rng.normal(size=(96,4)).astype(np.float32)
        y = (X[:,0]+X[:,1]>0).astype(int)
        samples = [([dict(box=BOX,features=x)],BOX if label else None,0 if label else -360)
                   for x,label in zip(X,y,strict=True)]
        model = fit.fit(samples)
        reference = ExtraTreesClassifier(n_estimators=96,max_depth=10,min_samples_leaf=6,
                                        max_features=.45,random_state=fit.SEED)
        reference.fit(X,y,sample_weight=np.where(y==1,3.,1.))
        with TemporaryDirectory() as d:
            path = Path(d)/'forest.json'
            pin = maps.clips.maps.seal(path,model)
            exported = read(path,pin)
            unseen = rng.normal(size=(24,4)).astype(np.float32)
            np.testing.assert_allclose(fit.classify(exported,unseen),
                                       reference.predict_proba(unseen)[:,1],rtol=0,atol=1e-12)
            with self.assertRaises(ValueError):
                fit.classify(exported,[[0.,0.,0.,np.nan]])
            with self.assertRaises(ValueError):
                fit.classify(exported,[[0.,0.]])
            path.write_text('{}')
            with self.assertRaises(ValueError):
                read(path,pin)

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from importlib.util import find_spec

ML = all(find_spec(n) for n in ('numpy','torch','cv2'))
if ML:
    import numpy as np
    from scripts.fire_burn_extent import (measure, detect, load_array, nbr, offsets_known, patches)
    from scripts.fire_extent_transfer import features, folds, fit, predict
    from scripts.fire_extent_edges import sample
    from scripts.fire_onset import fingerprint
    from scripts.fire_plume_check import alternate


@unittest.skipUnless(ML,"Needs the offline spatial model environment")
class ExtentTest(unittest.TestCase):
    def setUp(self):
        pair = np.zeros((2,48,48,3),np.uint16)
        pair[:,:,:] = (1500,500,4)
        pair[1,14:34,14:34] = (600,1700,5)
        self.pair = pair

    def test_boa_zero_missing_and_occlusion(self):
        a = self.pair[0]
        a[0,0,1] = 0
        a[0,1,2] = 9
        change,valid = nbr(a)
        self.assertFalse(valid[0,:2].any())
        self.assertEqual(change[1,1],.5)
        a[...,2] = 3
        valid, masks, floor = detect(self.pair)
        self.assertIsNone(floor)
        self.assertFalse(valid.any() or any(m.any() for m in masks.values()))

    def test_nominal_offset_must_not_pass_for_actual_shift(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/"pieces").mkdir()
            refs=[]
            for i,flag in enumerate([True,False]):
                raw=json.dumps(dict(properties={"earthsearch:boa_offset_applied":flag})).encode()
                (root/"pieces"/f"{i}.json").write_bytes(raw)
                refs.append(dict(key=str(i),stac_sha256=fingerprint(raw)))
            self.assertFalse(offsets_known(root,dict(frames=refs)))
            (root/"pieces/1.json").write_bytes(b"{}")
            with self.assertRaises(ValueError):
                offsets_known(root,dict(frames=refs))

    def test_bad_image_hash_and_grid(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            np.save(root/"a.npy",self.pair)
            row=dict(file="a.npy",sha256="bad")
            with self.assertRaises(ValueError):
                load_array(root,row,self.pair.shape)
            row["sha256"]=fingerprint((root/"a.npy").read_bytes())
            with self.assertRaises(ValueError):
                load_array(root,row,(48,48,2))

    def test_pair_direction_mask_and_patch_size(self):
        self.pair[1,20:22,:,2] = 8
        valid, masks, _=detect(self.pair)
        for k in ("absolute","relative"):
            self.assertFalse(masks[k][~valid].any())
            self.assertTrue(masks[k][17,17])
            self.assertFalse(detect(self.pair[::-1])[1][k].any())
        self.assertFalse(patches(np.eye(10,dtype=bool)).any())

    def test_strict_border_debits(self):
        target=np.array([[1,1,2,0,0]])
        valid=np.array([[1,1,1,1,0]],bool)
        pred=np.array([[1,0,1,1,0]],bool)
        self.assertAlmostEqual(measure(pred,valid,target)["iou"],1/3)
        self.assertAlmostEqual(measure(pred,valid,target==1)["iou"],1/4)

    def test_no_state_split(self):
        items=[dict(key=str(i),record=dict(fire_id=k+"00"))
               for i,k in enumerate(["AL","AZ","MO","CA","FL","AL","MO"])]
        groups=folds(items)
        self.assertEqual(set(sum(groups,[])),set(map(str,range(7))))
        self.assertTrue(any("0" in g and "5" in g for g in groups))
        with self.assertRaises(ValueError):
            folds(items[:3])

    def test_masked_pixels_have_no_input_influence(self):
        self.pair[:,10,10,2]=9
        valid, x=features(self.pair)
        self.pair[:,10,10,:2]=5500
        np.testing.assert_array_equal(x[valid],features(self.pair)[1][valid])

    def test_edge_training_and_saved_inference(self):
        target=np.zeros((48,48),np.uint8)
        target[12:36,12:36]=2
        target[14:34,14:34]=1
        bundle=sample(self.pair,target,np.random.default_rng(1))
        self.assertEqual(int(bundle[1].sum()),768)
        model=fit(dict(a=bundle),["a"],1)
        pred=predict(json.loads(json.dumps(model)),self.pair)[1]
        self.assertTrue(pred[24,24])
        self.assertFalse(pred[0,0])

    def test_camera_posthoc_never_changes_frozen_box(self):
        b=[.1,.1,.5,.5]
        data=[dict(dual=None,single=b,fused=None,secondary=None)]
        item=alternate(data,dict(single=dict(scale=2),fused=dict(scale=2)))[0]
        self.assertEqual(item['single'],[.1,.1,.5,.5])
        np.testing.assert_allclose(item['inner_single'],[.2,.2,.4,.4])
        self.assertIsNone(item['inner_fused'])

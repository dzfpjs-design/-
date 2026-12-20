"""Recovery, projection and score integrity. Generated inputs, no reserved imagery."""

import unittest

try:
    import numpy as np
    import torch
    from scripts import fire_region_compare as study, fire_region_audit as audit
    from scripts import fire_region_ceiling as ceiling, fire_region_landscape as landscape
except ModuleNotFoundError as exc:
    if exc.name not in ("cv2", "numpy", "PIL", "torch", "safetensors", "onnx", "onnxruntime"):
        raise
    raise unittest.SkipTest("requires the detector and training runtime") from exc


class Diagnostics(unittest.TestCase):
    def test_first_correct_is_not_retroactive(self):
        def row(t, answer, accurate):
            return dict(elapsed=t, hits=dict(plus_strict=dict(response=answer, iou50=accurate)))
        sample = dict(rows=[row(0, True, False), row(60, True, True)])
        self.assertEqual(study.first_prompt(sample), dict(first=0, first_correct=False, accurate=60))
        sample["rows"][0] = row(0, False, False)
        self.assertEqual(study.first_prompt(sample), dict(first=60, first_correct=True, accurate=60))
        self.assertEqual(study.first_report([sample])["by_second"], {60: 1})

    def test_global_decode_matches_frozen_model(self):
        head = study.extract.fit.head
        feature = np.random.default_rng(102).normal(size=(3, 5, 11, 21)).astype(np.float32)
        feature[:, 1:3] = np.tanh(feature[:, 1:3]) * .45
        expected = head.boxmodel.peaks(torch.tensor(feature))
        for y, row in zip(feature, expected, strict=True):
            x = study.model.attach([], y, head.boxmodel.ANCHOR)
            self.assertEqual(x["top"], row["score"])
            np.testing.assert_allclose(x["box"], row["box"], atol=1.e-10)

    def test_diagnostic_gives_no_credit_for_only_geometric_support(self):
        box = [.3, .3, .6, .6]
        wrong = [.1, .1, .2, .2]
        data = dict(raccoon=[[.5, box]], quokka=[[.4, box]])
        scores = dict(cuts=dict(learned=.3), weights=dict(coef=[0, 0, 0, 1], bias=0.))
        record = dict(box=box, p=.5, q=.4, overlap=1., local=.3)
        def diagnosis(rows, selected=None, primary=None):
            return audit.diagnose(data, rows, primary, selected, [box], scores)
        self.assertEqual(diagnosis([]), "no_local")
        self.assertEqual(diagnosis([record]), "threshold")
        record["local"] = .4
        self.assertEqual(diagnosis([record], wrong), "ranking")
        self.assertEqual(diagnosis([record], box, wrong), "existing")
        self.assertEqual(diagnosis([record], box), "located")
        data["raccoon"] = []
        self.assertEqual(diagnosis([]), "no_pair")
        self.assertEqual(audit.furthest([dict(stage="no_pair"), dict(stage="threshold")]), "threshold")

    def test_first_raw_matching_cell_can_be_below_cut_or_beyond_top_eight(self):
        raw = np.zeros(ceiling.SPEC, np.float32)
        raw[0, :, :10] = np.array([[30, 30, 12, 12, .94]]).T
        raw[0, :, 10] = [512, 512, 256, 256, .0003]
        truth = [[.375, .375, .625, .625]]
        value = ceiling.diagnostic(raw, truth)
        self.assertAlmostEqual(value["iou"], 1.)
        self.assertEqual(value["rank"], 11)
        self.assertEqual(ceiling.counts([dict(maximum=value["score"], retained=False)])["above_min"], 0)
        self.assertIsNone(ceiling.diagnostic(raw, [[.2, .2, .3, .3]]))
        with self.assertRaises(ValueError):
            ceiling.diagnostic(raw, [])

    def test_largest_region_score_never_leaks_into_an_unrelated_frame(self):
        raw = np.zeros(ceiling.SPEC, np.float32)
        raw[0, :, 0] = [512, 512, 128, 128, .8]
        box = [.4375, .4375, .5625, .5625]
        self.assertIsNone(ceiling.diagnostic(raw, [[0., 0., .2, .2]]))
        raw[:] = 0
        self.assertIsNone(ceiling.diagnostic(raw, [box]))

    def test_padding_removed_once_and_boxes_clipped(self):
        for h, w in ((270, 460), (460, 270), (400, 400)):
            tensor, size = landscape.prepare(np.zeros((h,w,3), np.uint8))
            self.assertEqual(max(size), landscape.EDGE)
            ph, pw = tensor.shape[-2:]
            self.assertEqual((ph % 32, pw % 32), (0, 0))
            self.assertLess(abs(size[0]/size[1]-w/h), .003)
            n = sum((pw//s)*(ph//s) for s in (8,16,32))
            raw = np.zeros((1,5,n), np.float32)
            raw[0, :, 0] = [.5*size[0], .75*size[1], .25*size[0], .5*size[1], .6]
            fixed = landscape.normalize(raw, (pw, ph), size)
            truth = [[.375, .5, .625, 1.]]
            self.assertAlmostEqual(ceiling.diagnostic(fixed, truth)["iou"], 1.)
            self.assertTrue(np.allclose(landscape.pixel.unproject(raw, (0,0,pw,ph), size)[0][1], truth[0]))
            with self.assertRaises(ValueError):
                landscape.normalize(raw, (pw+32, ph), size)


if __name__ == "__main__":
    unittest.main()

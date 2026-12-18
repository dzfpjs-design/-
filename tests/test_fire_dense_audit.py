from importlib.util import find_spec
import json
import os
from pathlib import Path
from unittest import TestCase, skipUnless
from unittest.mock import patch

VISION = all(find_spec(name) for name in ("cv2", "numpy", "torch"))
if VISION:
    from scripts import fire_dense_audit as audit
    from scripts import fire_dense_gallery as gallery


@skipUnless(VISION, "需要离线视觉环境")
class TestDenseAudit(TestCase):
    def test_threshold_and_baseline_priority(self):
        baseline = [.2, .2, .3, .3]
        old = [.3, .3, .4, .4]
        new = [.4, .4, .5, .5]
        link = dict(key="a", refs=["b", "c", "d"])
        item = dict(link, prediction=dict(score=-.25, box=new))
        self.assertIsNone(audit.candidate(item, link, 0.))
        self.assertEqual(audit.candidate(item, link, -.25), new)
        self.assertEqual(audit.paired(baseline, old, new), dict.fromkeys(audit.MODES, baseline))
        self.assertEqual(audit.paired(None, old, new), dict(base=None, temporal=old, dense=new))

    def test_mixed_keys_reordered_refs_and_missing_candidates(self):
        link = dict(key="x", refs=["a", "b", "c"])
        good = dict(link, prediction=dict(score=.5, box=[.2, .2, .3, .3]))
        for wrong in (dict(key="y"), dict(refs=link["refs"][::-1]), dict(prediction=None),
                      dict(prediction=dict(score=float("nan"), box=good["prediction"]["box"])),
                      dict(prediction=dict(score=1., box=[.7, .3, .2, .4]))):
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                audit.candidate(dict(good, **wrong), link, .5)

    def test_actual_duration_threshold_and_unfilled_minutes(self):
        def sample(t, detected):
            return dict(group="a", stamp=t, base=None, temporal=None, dense=detected)

        rows = [sample(0, True), sample(60, False), sample(240, False), sample(300, True),
                sample(601, True)]
        result = audit.watch(rows)
        self.assertEqual(result["gaps"][0]["missing"], 2)
        self.assertEqual(result["frames"], 5)
        self.assertIsNone(result["base"]["longest_seconds"])
        self.assertEqual(result["dense"]["count"], 2)
        self.assertEqual(result["dense"]["longest_seconds"], 300)
        self.assertEqual(result["dense"]["timestamps"], [0, 300, 601])
        with self.assertRaises(ValueError):
            audit.watch(rows[::-1])

    def test_changed_manifest_stops_before_comparison(self):
        with patch.object(audit, "source_pins", return_value={"choice": "tampered"}):
            with self.assertRaisesRegex(ValueError, "封存输入"):
                audit.run(Path("."))

    @skipUnless(os.getenv("GA_DENSE_AUDIT_ROOT"), "需要私有档案")
    def test_reproduce_three_archives_and_independently_count_spans(self):
        root = Path(os.environ["GA_DENSE_AUDIT_ROOT"])
        saved = json.loads((root/"季节值守"/"对照汇总.json").read_bytes())
        self.assertEqual(audit.run(root), saved)
        self.assertEqual(sum(v["frames"] for v in saved["external"].values()), 264)
        self.assertIsNone(saved["external_truth"])
        self.assertEqual(sum(v["missing"] for v in saved["fixed"].values()), 2)
        for part, data in saved["fixed"].items():
            self.assertEqual(data["frames"]+data["missing"], 1440 if part in audit.field.SHIFT else 360)
            for mode in audit.MODES:
                times = data[mode]["timestamps"]
                count = int(bool(times))+sum(b-a > 300 for a, b in zip(times, times[1:]))
                self.assertEqual(data[mode]["count"], count)
                self.assertTrue(set(data["base"]["timestamps"]) <= set(times))
                self.assertEqual(len(times), sum(g["frames"] for g in data[mode]["episodes"]))
        self.assertEqual(saved["historical"]["dense"]["early_views"], 28)

    def test_offline_diagnosis_does_not_promote_an_untriggered_candidate(self):
        near = dict(group='a', seconds=30, truth=[[.25,.25,.75,.75]], best=[.49,.49,.51,.51])
        values = gallery.diagnose([near,dict(near,seconds=60),dict(near,seconds=61)])
        self.assertEqual(values['center_inside'],(2,1))
        self.assertEqual(values['hypothetical_known_extent'],(2,1))
        self.assertNotIn('unthresholded',values)
        self.assertNotIn('hypothetical_known_center',values)

    @skipUnless(os.getenv("GA_DENSE_AUDIT_ROOT"), "需要私有档案")
    def test_original_frames_and_sealed_summary(self):
        root = Path(os.environ['GA_DENSE_AUDIT_ROOT'])
        data, values = gallery.compare(root)
        self.assertEqual((len(data['groups']),data['total']),(28,71))
        self.assertEqual(values['unthresholded'],(4,4))
        self.assertEqual(values['center_inside'],(17,14))
        self.assertEqual(values['hypothetical_known_center'],(12,10))
        self.assertEqual(values['hypothetical_known_extent'],(14,12))

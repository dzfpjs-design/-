import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from scripts import fire_fesb_single as single


BOX = (.1, .1, .2, .2)
OTHER = (.75, .75, .85, .85)


class TestFesbSingle(unittest.TestCase):
    def test_no_history_uses_primary_only_and_prefers_one_lead(self):
        def choose(primary, secondary, box=BOX):
            return single.propose(dict(primary=(primary, box), secondary=(secondary, OTHER)))

        self.assertIsNone(choose(.5, .95))
        self.assertIsNone(choose(.19, .49))
        self.assertEqual(choose(.20, .95), BOX)
        self.assertEqual(choose(.19, .5), OTHER)
        self.assertEqual(choose(.30, .5, (0, 0, .6, .1)), OTHER)

    def test_no_proposals_preserves_undefined_latency(self):
        self.assertEqual(single.cost([], 12), dict(
            calls=0, elapsed_ns=0, inference_ns=0, mean_extra_ns=0, mean_inference_ns=0,
            p95_call_ns=None
        ))

    def test_checkpoint_reuse_and_damage(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)/"probe.json"
            key = dict(lead=list(BOX), pixels="pixels", plan="plan")
            with patch.object(single, "infer", return_value={"score": .66}) as infer:
                first = single.checkpoint(path, key, b"", None)
                self.assertEqual(single.checkpoint(path, key, b"", None), first)
                with self.assertRaises(ValueError):
                    single.checkpoint(path, dict(key, plan="other"), b"", None)
                data = json.loads(path.read_bytes())
                data["payload"]["response"]["score"] = .9
                path.write_text(json.dumps(data))
                with self.assertRaises(ValueError):
                    single.checkpoint(path, key, b"", None)
                infer.assert_called_once()

    @unittest.skipUnless(importlib.util.find_spec("numpy"), "需要 NumPy")
    def test_original_input_one_call_and_mapped_box(self):
        import numpy as np
        frame = np.zeros((576, 720, 3), np.uint8)
        detector = Mock(return_value=(.75, (.2, .2, .4, .4)))
        with patch("generic_agents.smoke_detector._decode", return_value=frame):
            out = single.infer(b"", single.base.digest(frame.tobytes()), BOX, detector)
        detector.assert_called_once()
        self.assertEqual(detector.call_args.args[0].shape, (288, 360, 3))
        self.assertEqual(out["region"], (0, 0, 360, 288))
        self.assertEqual(out["box"], list(BOX))

    @unittest.skipUnless(importlib.util.find_spec("numpy"), "需要 NumPy")
    def test_alignment_and_negative_leads_are_scored(self):
        import numpy as np
        mask = np.zeros((20, 20), bool)
        full = (.2, BOX)
        aligned = dict(score=.5, box=BOX)
        negative = single.compare(mask, full, BOX, aligned)
        self.assertTrue(negative["union"])
        self.assertFalse(negative["union_center"])
        mask[3, 3] = True
        hit = single.compare(mask, full, BOX, aligned)
        self.assertTrue(hit["union_center"])
        rejection = single.compare(mask, full, BOX, dict(score=.93, box=OTHER))
        self.assertFalse(rejection["accepted"])
        with self.assertRaises(ValueError):
            single.compare(mask, full, BOX, None)
        with self.assertRaises(ValueError):
            single.compare(mask, (.5, BOX), BOX, aligned)
        summary = single.summarize([dict(frame=0, **negative), dict(frame=1, **hit)])
        self.assertEqual(summary["union_center_first"], 1)
        self.assertEqual(summary["unmarked_calls"], 1)
        self.assertEqual(summary["union_negative"], 1)

    @unittest.skipUnless(os.getenv("GA_FESB_SOURCE") and os.getenv("GA_FESB_RESULT"),
                         "需要私有分割及封存结果")
    def test_replay_matches_sealed_fesb(self):
        source, baseline = map(Path, [os.environ["GA_FESB_SOURCE"], os.environ["GA_FESB_RESULT"]])
        folder = baseline/"single"
        _, records = single.inputs(source, baseline)
        report = json.loads((folder/"report.json").read_bytes())
        frozen = single.prior.checked(folder/"locked.json", report["locked"])
        plan = single.prior.checked(folder/"plan.json", frozen["plan"])
        self.assertEqual(plan["baseline"], single.prior.BASELINE)
        responses = []
        scores = {name: [] for name in single.base.ARCHIVES}
        for name, pred, lead, _, bmp in records:
            n = pred["frame"]
            response = None
            if lead:
                path = folder/f"{name}-{n:04d}.json"
                result = single.prior.checked(path, frozen["predictions"][path.name])["payload"]
                self.assertEqual(result["key"]["jpeg"], pred["jpeg"])
                self.assertEqual(result["key"]["lead"], list(lead))
                response = result["response"]
                responses.append(response)
            metrics = single.compare(single.base.truth(bmp), pred["primary"], lead, response)
            scores[name].append(dict(frame=n, **metrics))
        self.assertEqual(len(responses), len(plan["proposals"]))
        self.assertEqual(len(responses), len(frozen["predictions"]))
        self.assertEqual(report["cost"], single.cost(responses, len(records)))
        for name, rows in scores.items():
            expected = report["archives"][name]
            self.assertEqual(single.prior.checked(folder/(name+".scores.json"), expected["rows"]), rows)
            self.assertEqual(dict(**single.summarize(rows), rows=expected["rows"]), expected)

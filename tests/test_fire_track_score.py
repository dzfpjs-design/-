"""One-to-one localization, transition denominators and frozen replay integrity."""
from importlib.util import find_spec
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

READY = all(find_spec(m) for m in ("numpy", "cv2", "PIL"))
if READY:
    from scripts import fire_track_score as score
    from scripts.fire_onset import lock, fingerprint
    from scripts.fire_plume_inputs import file_sha


LEFT = [0, 0, .5, 1]
RIGHT = [.5, 0, 1, 1]
HALF = [0, 0, .25, 1]


def prop(box, conf=.5):
    return {"score": conf, "box": box}


def row(key, full=(), secondary=(), zoom=()):
    return dict(key=key, primary=dict(full=list(full), zoom=list(zoom)),
                secondary=dict(full=list(secondary), zoom=[]))


def step(i=0, j=0, dt=60):
    return dict(a=dict(digest="a", stamp=0, index=i, box=[LEFT, RIGHT][i]),
                b=dict(digest="b", stamp=dt, index=j, box=[LEFT, RIGHT][j]),
                group="g", pool="concurrent", witness="w", dt=dt,
                same_plume=i == j, same_fire=None)


@unittest.skipUnless(READY, "Requires offline smoke environment")
class TrackReplay(unittest.TestCase):
    def test_maximum_matching_beats_greedy_and_never_reuses_proposal(self):
        other = [.2, 0, .7, 1]
        shared = prop([.1, 0, .6, 1], .9)
        self.assertEqual(score.match([LEFT, other], [shared, prop(LEFT)]), {0: 1, 1: 0})
        self.assertEqual(len(score.match([LEFT, other], [shared])), 1)
        self.assertEqual(score.match([LEFT], [prop(HALF)]), {0: 0})
        self.assertEqual(score.match([LEFT], []), {})
        self.assertEqual(score.match([], [shared]), {})
        with self.assertRaises(ValueError):
            score.match([LEFT], [prop([0, 0, float("nan"), 1])])

    def test_max_total_overlap_then_score_and_stable_ties(self):
        candidates = [prop(HALF, .99), prop(LEFT, .5), prop(LEFT, .6), prop(LEFT, .6)]
        self.assertEqual(score.match([LEFT], candidates), {0: 2})

    def test_methods_threshold_and_cross_model_nms(self):
        center = [.25, 0, .75, 1]
        item = row("a", [prop(RIGHT, .2), prop(LEFT)], [prop(LEFT, .9)], [prop(center)])
        self.assertEqual(score.select(item, "top1", .2), [prop(LEFT)])
        self.assertEqual(score.select(item, "primary", .2), [prop(LEFT), prop(RIGHT, .2)])
        self.assertEqual(score.select(item, "dual", .5), [prop(LEFT, .9)])
        self.assertEqual(score.select(item, "tiled", .5), [prop(LEFT, .9), prop(center)])
        self.assertEqual(score.select(item, "primary", .5), [prop(LEFT)])
        for method, cutoff in (("merged", .1), ("dual", .09)):
            with self.assertRaises(ValueError):
                score.select(item, method, cutoff)

    def test_link_gates_on_time_and_half_overlap(self):
        self.assertTrue(score.link(LEFT, HALF, 240))
        self.assertFalse(score.link(LEFT, RIGHT, 1))
        self.assertFalse(score.link(None, LEFT, 1))
        self.assertFalse(score.link(LEFT, [0, 0, .24, 1], 1))
        for dt in (-1, 0, 241):
            self.assertFalse(score.link(LEFT, LEFT, dt))

    def test_missing_either_side_is_never_correct_separation(self):
        cases = [step(0, 1), step(1, 0), step(1, 1), step(), step(dt=241)]
        result = score.transitions(cases, dict(a={0: LEFT}, b={0: LEFT}))
        diff, same = result["different"], result["same"]
        self.assertEqual((diff["missing_first_only"], diff["missing_second_only"]), (1, 1))
        self.assertEqual((diff["eligible"], diff["both_localized"], diff["unlinked"]), (2, 0, 0))
        self.assertEqual((same["missing_both"], same["linked"], same["outside_window"]), (1, 1, 1))
        result = score.transitions([step(0, 1), step()], dict(a={0: LEFT}, b={0: RIGHT, 1: LEFT}))
        self.assertEqual(result["different"]["linked"], 1)
        self.assertEqual(result["same"]["unlinked"], 1)

    def test_multi_complete_and_unmatched_burden_are_separate(self):
        extra = prop([.25, 0, .75, 1])
        preds = dict(a=row("a", [prop(LEFT), prop(RIGHT), extra]), b=row("b"))
        frames = dict(a=dict(boxes=[LEFT, RIGHT]), b=dict(boxes=[LEFT, RIGHT]))
        result = score.evaluate(frames, preds, [step()], "primary", .5)
        self.assertEqual((result["hits"], result["missed"], result["unmatched"]), (2, 2, 1))
        self.assertEqual((result["multi_images"], result["multi_complete"]), (2, 1))
        self.assertEqual(result["same"]["missing_second_only"], 1)

    def test_bad_endpoint_witness_and_duplicates_rejected(self):
        frames = {key: dict(group="g", pool="concurrent", stamp=t, site="x",
                            size=[128, 128], boxes=[LEFT, RIGHT])
                  for key, t in zip("abw", (0, 60, 120))}
        score.check_pairs(frames, [step()])
        item = step()
        for bad in ([item, item], [dict(item, witness="a")], [dict(item, same_fire=True)],
                    [dict(item, dt=30)], [dict(item, a=dict(item["a"], index=-1))],
                    [dict(item, b=dict(item["b"], box=RIGHT))]):
            with self.assertRaises(ValueError):
                score.check_pairs(frames, bad)

    def test_changed_source_or_prediction_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            data = root / "跟踪核验"
            (data / "多目标").mkdir(parents=True)
            image = root / "frame.jpg"
            image.write_bytes(b"frame")
            key = fingerprint(b"frame")
            raw = dict(file=image.name, digest=key)
            pieces = dict(inputs=[raw], annotations=[dict(raw, boxes=[LEFT])], pairs=[])
            files = {}
            for name, value in pieces.items():
                path = data / (name + ".json")
                lock(path, value)
                files[name] = file_sha(path)
            plan = dict(code=file_sha(Path(score.fire_track_detect.__file__)), source=files["inputs"])
            lock(data / "lock.json", dict(files=files))
            lock(data / "多目标/plan.json", plan)
            path = data / "多目标/predictions.json"
            lock(path, dict(plan=plan, values=[row(key)]))
            with patch.dict(score.PINS, {k: file_sha(data / k) for k in score.PINS}):
                self.assertEqual(list(score.load(root)[0]), [key])
                image.write_bytes(b"changed")
                with self.assertRaisesRegex(ValueError, "Source JPEG"):
                    score.load(root)
                image.write_bytes(b"frame")
                path.write_bytes(path.read_bytes() + b" ")
                with self.assertRaisesRegex(ValueError, "Input changed"):
                    score.load(root)

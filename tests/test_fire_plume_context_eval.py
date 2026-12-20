"""Boundary checks for camera-only offline selection and the separate evidence view."""

from copy import deepcopy
from tempfile import TemporaryDirectory
from pathlib import Path
import unittest

try:
    import numpy as np
    from scripts import fire_plume_context as rank, fire_plume_context_fit as fit
    from scripts import fire_plume_context_eval as metric
    from scripts.fire_plume_context_review import render
    from scripts.fire_scene_candidates import _verify, notify, read, seal
except ModuleNotFoundError as exc:
    if exc.name not in {"torch", "numpy", "PIL", "cv2"}:
        raise
    raise unittest.SkipTest("requires the local camera model runtime") from exc

A = [0.1, 0.1, 0.2, 0.2]
B = [0.5, 0.5, 0.6, 0.6]


def item(box=A, refined=None):
    return dict(box=refined or box, original=box, valid=True, source=0.75, score=0.8)


def exposure(**kwargs):
    sample = dict(
        good=True,
        current=None,
        alarm=False,
        follow=False,
        history=dict(extra=None, ready=True),
        monitor_fill=dict(extra=None),
        group="a",
        stamp=100,
        lag=0,
        event="one",
        boxes=[A],
    )
    for name in metric.METHODS:
        sample.setdefault(name, {})["total"] = None
    return {**sample, **kwargs}


def scores(limit=-1):
    return {
        k: dict(
            limit=limit,
            model=dict(mean=[0.0] * w, scale=[1.0] * w, weights=[0.0] * (w + 1)),
        )
        for k, w in fit.ARMS.items()
    }


class Evidence(unittest.TestCase):
    def test_half_exact_partial_and_zero_are_distinct(self):
        for box, cause in [
            ([0.1, 0.1, 0.15, 0.2], "matched"),
            ([0.1, 0.1, 0.14999, 0.2], "centered"),
            ([0.19, 0.19, 0.3, 0.3], "partial"),
            ([0.2, 0.2, 0.3, 0.3], "disjoint"),
        ]:
            d = metric.geometry([item(box)], [A])
            self.assertEqual(d["geometry"], cause)
            self.assertEqual(bool(d["matched"]), cause == "matched")
        self.assertIsNone(metric.geometry([item(B)], [A])["best"])
        self.assertEqual(metric.geometry([], [A])["geometry"], "missing")
        self.assertEqual(metric.geometry([item(B, A)], [A, B])["matched"], [0, 1])

    def test_unavailable_oversize_and_protected_never_count_as_selectable(self):
        huge = [0.1, 0.1, 0.5, 0.5]
        samples = [
            exposure(boxes=[huge]),
            exposure(alarm=True),
            exposure(good=False),
            exposure(state="changed"),
            exposure(event="two"),
            exposure(lag=60),
            exposure(lag=61),
        ]
        report = metric.upper_bound(
            samples,
            [[item(huge)], [item()], [item()], [item()], [], [item()], [item()]],
        )
        self.assertEqual(report["windows"]["before_60"]["selectable_events"], 0)
        window = report["windows"]["inclusive"]
        self.assertEqual(
            window["causes"], dict(protected=4, no_history=1, selectable=1)
        )
        self.assertEqual(window["selectable_events"], 1)
        self.assertFalse(any(window["hits"].values()))

    def test_changing_truth_and_event_clock_does_not_drive_proposals(self):
        inputs = [item(A, B)]
        x = rank.SceneHistory().step("a", 100, inputs)
        selected = metric.display(exposure(), inputs, x, scores())
        self.assertEqual(
            selected,
            metric.display(exposure(lag=-1, boxes=[B], event="z"), inputs, x, scores()),
        )
        self.assertEqual(selected["context"]["total"], A)
        self.assertFalse(any(metric.choose(inputs, x, scores(0)).values()))
        for field in (
            dict(alarm=True),
            dict(follow=True),
            dict(current=B),
            dict(good=False),
            dict(state="missing"),
        ):
            out = metric.display(exposure(**field), inputs, x, scores())
            self.assertTrue(
                all(
                    p["total"] == field.get("current") and not p["extra"]
                    for p in out.values()
                )
            )

    def test_standalone_new_arm_cannot_overwrite_preserved_cue(self):
        inputs = [item(A, B)]
        x = rank.SceneHistory().step("a", 100, inputs)
        s = exposure()
        s["history"]["extra"] = B
        chosen = metric.display(s, inputs, x, scores())
        for arm in ("agreement", "preserve", "rise"):
            self.assertEqual(chosen[arm]["total"], B)
        self.assertEqual(chosen["photo"]["total"], A)

    def test_agreement_is_local_and_rise_needs_history(self):
        s = exposure()
        s["monitor_fill"]["extra"] = A
        x = np.zeros((2, rank.SPATIAL + rank.HISTORY))
        res = metric.display(s, [item()], x, scores())
        self.assertEqual(res["agreement"]["total"], A)
        self.assertIsNone(res["rise"]["total"])
        x[1, rank.SPATIAL :] = 1
        res = metric.display(s, [item(B, A)], x, scores())
        self.assertIsNone(res["agreement"]["total"])
        self.assertEqual(res["rise"]["total"], A)

    def test_split_and_background_time_are_enforced(self):
        rows = [
            dict(
                split="train", event="a", stamp=1000 + i, t=i, box=A if i >= 0 else None
            )
            for i in (-300, -299, 0, 60)
        ]
        xs = [np.zeros((2, rank.SPATIAL))] * 4
        (x, y, w), counts = fit.examples(rows, [[item()]] * 4, xs)
        self.assertEqual([r["eligible"] for r in counts], [1, 1, 1])
        self.assertAlmostEqual(sum(w), 1.0)
        self.assertAlmostEqual(sum(np.array(y) * w), 0.5)
        self.assertEqual(len(x), 6)
        with self.assertRaises(ValueError):
            fit.calibration(rows, xs, {})
        rows[0]["split"] = "valid"
        with self.assertRaises(ValueError):
            fit.examples(rows, [[item()]] * 4, xs)

    def test_bad_training_weights_or_class_rejected(self):
        try:
            import scipy.optimize  # noqa: F401
        except ModuleNotFoundError:
            self.skipTest("needs local model optimizer")
        x = np.ones((2, rank.SPATIAL))
        x[0, 0] = -1.0
        for y, w in [
            ([0, 0], [1.0, 1.0]),
            ([0, 1], [0.0, 1.0]),
            ([0, 1], [1.0, float("nan")]),
        ]:
            with self.assertRaises(ValueError):
                rank.fit(x, y, w, rank.SPATIAL)
        logits = rank.logits(rank.fit(x, [0, 1], [1.0, 1.0], rank.SPATIAL), x)
        self.assertLess(logits[0], 0)
        self.assertGreater(logits[1], 0)

    def test_unavailable_inputs_and_changed_peak_cannot_be_resumed(self):
        entry = dict(scores=[item() for _ in range(20)], state="ok", watch="a")
        ref = dict(scores=[item(), item()], state="ok", watch="a")
        _verify(entry, ref)
        for field, value in (("score", 0.81), ("valid", False), ("box", B)):
            copy = deepcopy(entry)
            copy["scores"][0][field] = value
            with self.assertRaises(ValueError):
                _verify(copy, ref)
        entry["state"] = "missing"
        with self.assertRaises(ValueError):
            _verify(entry, dict(ref, state="missing"))

    def test_checkpoint_is_idempotent_but_corruption_is_rejected(self):
        with TemporaryDirectory() as d:
            path = Path(d)
            payload = [item()]
            pin = seal(path / "0.json", payload)
            for _ in range(2):
                notify(path / "0.done", pin)
                self.assertEqual(
                    read(path, "0", (path / "0.done").read_text()), payload
                )
            with self.assertRaises(ValueError):
                notify(path / "0.done", "f" * 64)
            (path / "0.json").write_bytes(b"[]")
            with self.assertRaises(ValueError):
                read(path, "0", pin)

    def test_review_keeps_raw_text_out_of_executable_html(self):
        html = render([{"note": "</script><script src=q>"}]).decode()
        self.assertEqual(html.count("</script>"), 1)
        self.assertNotIn("<script src=q>", html)
        self.assertNotIn("@@CASES@@", html)

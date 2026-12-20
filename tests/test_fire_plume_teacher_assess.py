"""Equal incremental review effort must preserve actual operational cues."""

import unittest

try:
    from scripts import fire_plume_teacher_assess as study
except ModuleNotFoundError as exc:
    if exc.name not in {"torch", "numpy", "cv2", "PIL", "scipy"}:
        raise
    raise unittest.SkipTest("needs offline computer vision packages") from exc


class IncrementalReview(unittest.TestCase):
    def test_budget_handles_margin_and_does_not_break_ties(self):
        values = [0.42, 0.4100001, 0.41, 0.38]
        limit = study.budget(values[::-1], 2)
        self.assertEqual(
            [study.eligible(x, limit) for x in values], [True, True, False, False]
        )
        for scores, n in (
            ([0.1, 0.1], 1),
            (values, 0),
            (values, len(values)),
            ([0.2, 0.8, 0.8], 1),
        ):
            with self.assertRaises(ValueError):
                study.budget(scores, n)

    def test_primary_alarm_followup_or_missing_history_cannot_be_replaced(self):
        a, b = [0.1, 0.1, 0.2, 0.2], [0.3, 0.3, 0.4, 0.4]
        original = dict(good=True, current=None, alarm=False, follow=False)
        value = dict(state="ok", predictions={"quality": [dict(score=0.71, box=b)]})
        row = dict(original)
        study.attach(row, "planned", value, 0.5)
        self.assertEqual(row["planned"], dict(ready=True, total=b, extra=b))
        for change in (
            dict(alarm=True),
            dict(follow=True),
            dict(current=a),
            dict(good=False),
        ):
            row = dict(original, **change)
            study.attach(row, "planned", value, 0.5)
            self.assertIsNone(row["planned"]["extra"])
            self.assertEqual(row["planned"]["total"], row["current"])
        for state in ("alignment", "history"):
            row = dict(original)
            study.attach(row, "planned", dict(value, state=state), 0.5)
            self.assertEqual(row["planned"], dict(ready=False, extra=None, total=None))

    def test_broad_or_below_threshold_never_selects_next_box(self):
        row = dict(good=True, current=None, alarm=False, follow=False)
        point = dict(box=[0.4, 0.4, 0.5, 0.5], score=0.7)
        for bad in (dict(point, box=[0.0, 0.0, 1.0, 1.0]), dict(point, score=0.500001)):
            entry = dict(state="ok", predictions={"quality": [bad, point]})
            study.attach(row, "candidate", entry, 0.5)
            self.assertIsNone(row["candidate"]["total"])

    def test_lower_bound_includes_scores_tied_with_correct_candidate(self):
        values = [0.5, 0.8, 0.5, 0.4]
        point = dict(score=0.5, peak=1)
        self.assertEqual(study.minimum_reviews(values, point, True, True), 3)
        for a, b in ((True, False), (False, True)):
            self.assertIsNone(study.minimum_reviews(values, point, a, b))
        self.assertIsNone(
            study.minimum_reviews(values, dict(point, peak=2), True, True)
        )
        self.assertIsNone(
            study.minimum_reviews(values, dict(point, score=0.000001), True, True)
        )


class PrivateReview(unittest.TestCase):
    def test_comparison_rejects_other_views_or_long_gaps(self):
        from scripts.fire_plume_teacher_view import previous

        first = dict(site="s", group="g", event="e", stamp=1, digest="p", size=[20, 20])
        next_frame = dict(first, stamp=61, digest="q")
        self.assertEqual(previous([first, next_frame], 1), 60)
        for field, bad in (
            ("site", "t"),
            ("group", "h"),
            ("event", "i"),
            ("stamp", 1),
            ("stamp", 152),
            ("digest", "p"),
            ("size", [20, 21]),
        ):
            with self.assertRaises(ValueError):
                previous([first, dict(next_frame, **{field: bad})], 1)
        with self.assertRaises(ValueError):
            previous([first, next_frame], 0)

    def test_rejects_path_escape_and_script_end_tags(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from scripts.fire_plume_teacher_view import picture, render

        with TemporaryDirectory() as root:
            with self.assertRaises(ValueError):
                picture(Path(root).resolve(), dict(file="../outside.jpg"))
        text = render({}, [dict(event="</script><script>throw 1</script>")])
        self.assertEqual(text.count("</script>"), 1)
        self.assertIn("default-src 'none'", text)
        self.assertIn("img-src data:", text)
        self.assertNotIn("/*LIST*/", text)

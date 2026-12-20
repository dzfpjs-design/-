"""No archived images or model dependencies are needed for these checks."""

from pathlib import Path
import tempfile
import unittest

from scripts import fire_stream_gaps as study


A = [.2, .3, .25, .45]
B = [.7, .6, .8, .75]


def diagnose(box=A, passed=True, *, base=None, joint=None, primary=A, score=.20, t=0):
    return study.diagnose(t, [A], base, joint, dict(before=box, prompt=passed) if box else None,
                          dict(box=primary, primary=score, secondary_box=B, secondary=.1))


class CameraGaps(unittest.TestCase):
    def test_empty_and_wrong_location_are_separate(self):
        self.assertEqual(study.cause([diagnose(None)]), "no_box")
        self.assertEqual(study.cause([diagnose(None), diagnose(B)]), "location")

    def test_do_not_mix_correct_frame_and_passing_score_from_different_times(self):
        same = diagnose(passed=False)
        other = diagnose(B, t=12)
        self.assertTrue(same["aligned"])
        self.assertEqual(study.cause([same, other]), "score")
        self.assertEqual(study.cause([same, diagnose(score=.19, t=59)]), "no_weak")
        self.assertEqual(study.cause([same, diagnose(primary=B)]), "no_alignment")

    def test_retaining_original_can_coexist_with_lack_of_support(self):
        row = diagnose(base=B, joint=B, primary=B, score=.7)
        self.assertEqual(study.cause([row]), "original_preserved")
        self.assertTrue(row["second"])
        self.assertFalse(row["aligned"])
        with self.assertRaises(ValueError):
            diagnose(base=B, joint=A, primary=B, score=.7)

    def test_hit_excluded_from_gap_analysis_and_joint_requires_evidence(self):
        with self.assertRaises(ValueError):
            study.cause([diagnose(joint=A)])
        with self.assertRaises(ValueError):
            diagnose(joint=A, score=.19)

    def test_early_group_is_added_only_if_original_was_silent(self):
        rows = [dict(t=-61, shown=True, box=B, base=False), dict(t=-1, shown=True, box=A, base=True),
                dict(t=0, shown=True, box=A, base=True)]
        self.assertEqual(study.previous(rows, [A]), dict(added=False, times=[61, 1], overlaps=[0., 1.]))
        self.assertTrue(study.previous(rows[:1], [A])["added"])
        self.assertIsNone(study.previous(rows[2:], [A]))

    def test_frozen_summary_and_changed_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp).resolve()/"audit.json"
            key = study.save(target, dict(total=7))
            self.assertEqual(study.save(target, dict(total=7)), key)
            with self.assertRaises(ValueError):
                study.save(target, dict(total=6))
            self.assertEqual(study.load(target, key), dict(total=7))
            target.write_text("{}")
            with self.assertRaises(ValueError):
                study.load(target, key)

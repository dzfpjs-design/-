"""Synthetic-only camera clock and frozen proposal tests."""

from copy import deepcopy
from unittest import TestCase

from scripts import fire_restart_watch as watch


def inputs():
    row = dict(file="frame", digest="x", stamp=12, size=[640, 480], group="A")
    outputs = {
        "raccoon": [dict(row, boxes=[[0.3, [0.1, 0.2, 0.3, 0.4]]])],
        "quokka": [dict(row, boxes=[[0.7, [0.1, 0.2, 0.3, 0.4]]])],
    }
    return [row], outputs


class Watch(TestCase):
    def test_broken_midnight_and_mixed_site(self):
        rows = [dict(stamp=i * 60, digest=str(i), site="A") for i in range(2880)]
        watch.continuity(rows)
        for change in (dict(site="B"), dict(digest="100"), dict(stamp=1440 * 60 + 3)):
            with self.assertRaises(ValueError):
                watch.continuity(
                    rows[:1440] + [dict(rows[1440], **change)] + rows[1441:]
                )

    def test_binding_either_model_to_wrong_frame_fails(self):
        for key in watch.FIELDS:
            rows, outputs = inputs()
            outputs["raccoon"][0][key] = None
            with self.assertRaises(ValueError):
                watch.join(rows, outputs, {})

    def test_missing_output_and_malformed_model(self):
        rows, outputs = inputs()
        for alteration in ([], [dict(rows[0], boxes=[[0.9, [0.7, 0.1, 0.5, 0.3]]])]):
            with self.assertRaises(ValueError):
                watch.join(rows, dict(outputs, quokka=alteration), {})
        with self.assertRaises(ValueError):
            watch.join(rows, {"raccoon": outputs["raccoon"]}, {})

    def test_exact_probe_and_matching_policy(self):
        rows, outputs = inputs()
        cache = {}
        watch.join(rows, outputs, cache)
        replay = deepcopy(cache)
        out = watch.verified_decisions(cache, replay, {"x"})
        self.assertEqual(out["x"], watch.consensus.decide(**cache["x"]))
        self.assertEqual(out["x"]["agreement"][0], 0.3)
        with self.assertRaises(ValueError):
            watch.join(rows, outputs, cache)
        with self.assertRaises(ValueError):
            watch.verified_decisions(cache, {}, {"x"})
        replay["x"]["quokka"][0][0] = 0.7000001
        with self.assertRaises(ValueError):
            watch.verified_decisions(cache, replay, {"x"})

"""Synthetic camera clocks, archived detections and paired review decisions."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

try:
    from scripts import fire_plume_transmission as trial
    from scripts import fire_plume_transmission_pair as pair
    from scripts import fire_plume_transmission_score as study
    from scripts import fire_transmission_lossless as cap
except ModuleNotFoundError as exc:
    if exc.name not in {"torch", "numpy", "cv2", "PIL", "av", "scipy"}:
        raise
    raise unittest.SkipTest("needs offline vision packages") from exc


BOX = [.25, .25, .375, .375]
NEAR = [.265625, .25, .390625, .375]
FAR = [.625, .25, .75, .375]
LIMITS = {arm: dict(limit=.5) for arm in trial.ARMS}


def frame(i, stamp, group="east", previous=None, rgb=.1):
    identity = dict(group=group, stamp=stamp, size=[960, 640], source_size=[1920, 1080],
                    digest=f"source-{i}", watch=f"jpeg-{i}", previous=previous or [])
    points = {m: dict(score=.1, box=BOX) for m in trial.ARMS}
    points["rgb"] = dict(score=rgb, box=NEAR)
    return dict(id=i, identity=identity, points=points)


def attach(frames, **last):
    identities = [f["identity"] for f in frames]
    rows = [dict(group=i["group"], stamp=i["stamp"], good=True, alarm=False,
                 follow=False, current=None) for i in identities]
    rows[-1].update(last)
    predictions = [dict(id=f["id"], points=f["points"]) for f in frames]
    return rows, pair.attach(rows, identities, predictions, LIMITS)


class TransmissionTest(unittest.TestCase):
    def test_one_unavailable_reference_prevents_claiming_a_lossless_pair(self):
        rows = [frame(i, i * 60, previous=[i-1, i-2, i-3] if i >= 3 else [])["identity"]
                for i in range(8)]
        items = [dict(id=i, arm="rgb", gap=60) for i in (4, 7)]
        self.assertEqual(cap.required(rows, items[0]), [0, 1, 2, 3, 4])
        with patch.object(cap, "measure", side_effect=lambda _, i: dict(
                id=i, png=i != 0, size=100, standard=10)):
            report = cap.audit(SimpleNamespace(identity=rows), list(range(8)),
                               items, SimpleNamespace(map=map))
        self.assertEqual((report["samples"], report["fallbacks"]), (8, 1))
        self.assertEqual((report["affected"], report["eligible"]), ([4], [7]))
        rows[0]["group"] = "other"
        with self.assertRaises(ValueError):
            cap.required(rows, items[0])

    def test_reference_slots_are_camera_local_and_clear_on_resize_or_outage(self):
        rows = [dict(group=g, stamp=t) for t in (0, 60, 120, 270, 330, 390, 450, 510, 661)
                for g in ("east", "west")]
        files = [dict(size=[960, 640] if r["group"] == "east" and r["stamp"] >= 330
                           else [1920, 1080]) for r in rows]
        refs = trial.histories(rows, files)
        self.assertEqual(refs[6], [4, 2, 0])  # Exactly 150 s is still allowed.
        self.assertEqual(refs[7], [5, 3, 1])
        self.assertEqual([refs[i] for i in (8, 10, 12)], [[], [], []])
        self.assertEqual(refs[9], [7, 3, 1])
        self.assertEqual(refs[14], [12, 10, 8])
        self.assertEqual((refs[16], refs[17]), ([], []))

    def test_reject_duplicate_or_backwards_camera_clock(self):
        for stamps in ((50, 50), (51, 50)):
            with self.subTest(stamps=stamps), self.assertRaises(ValueError):
                trial.histories([dict(group="east", stamp=t) for t in stamps],
                                [dict(size=[960, 640])] * 2)

    def test_cached_points_must_match_available_history_and_arms(self):
        item = dict(id=0, sizes=[32000, 56000], points=frame(0, 60)["points"])
        block = dict(inputs="pin", start=0, rows=[item])
        identity = dict(reason="ok", independent=[])
        with self.assertRaises(ValueError):
            trial.validate(block, "pin", [identity], 0)
        item["points"]["independent"] = None
        self.assertEqual(trial.validate(block, "pin", [identity], 0), [item])
        for arm in ("watch", "rgb"):
            with self.subTest(arm=arm), self.assertRaises(ValueError):
                broken = dict(item, points=dict(item["points"], **{arm: None}))
                trial.validate(dict(block, rows=[broken]), "pin", [identity], 0)

    def test_two_distinct_exposures_with_immediate_neighbor_required(self):
        prev = frame(0, 100)
        for gap in (47, 48, 72, 73):
            now = frame(1, 100 + gap, previous=[0], rgb=.8)
            with self.subTest(gap=gap):
                self.assertEqual(pair.match(now, prev, "rgb", .5), NEAR if gap in (48, 72) else None)
        for change in (dict(group="west"), dict(source_size=[960, 640]), dict(size=[640, 480]),
                       dict(digest="source-0"), dict(watch="jpeg-0"), dict(previous=[]),
                       dict(previous=[2, 0])):
            now = frame(1, 160, previous=[0], rgb=.8)
            now["identity"].update(change)
            with self.subTest(change=change):
                self.assertIsNone(pair.match(now, prev, "rgb", .5))

    def test_both_encodings_and_both_times_must_agree_on_location(self):
        for shifted in (("watch",), ("rgb",), ("watch", "rgb")):
            for index in (0, 1):
                frames = [frame(0, 100), frame(1, 160, previous=[0], rgb=.8)]
                for arm in shifted:
                    frames[index]["points"][arm]["box"] = FAR
                with self.subTest(index=index, shifted=shifted):
                    self.assertIsNone(pair.match(frames[1], frames[0], "rgb", .5))

    def test_interleaving_and_score_margin_never_backdate_a_cue(self):
        frames = [frame(0, 100, rgb=.8), frame(1, 145, "west"),
                  frame(2, 160, previous=[0], rgb=.5 + 1e-5)]
        self.assertEqual(attach(frames)[1], [])
        frames[-1]["points"]["rgb"]["score"] = .501
        rows, extra = attach(frames)
        self.assertEqual(extra, [dict(id=2, arm="rgb", box=NEAR, gap=60)])
        self.assertIsNone(rows[0]["rgb"]["total"])
        self.assertIsNone(rows[2]["baseline"]["total"])
        self.assertEqual(rows[2]["rgb"]["total"], NEAR)

    def test_do_not_override_an_existing_alert_review_cue_or_quality_block(self):
        frames = [frame(0, 100), frame(1, 160, previous=[0], rgb=.8)]
        for flags in (dict(current=FAR), dict(alarm=True), dict(follow=True), dict(good=False)):
            with self.subTest(flags=flags):
                rows, extra = attach(frames, **flags)
                self.assertEqual(extra, [])
                self.assertEqual(rows[-1]["rgb"]["total"], flags.get("current"))
        frames[-1]["points"]["watch"]["score"] = .8
        rows, extra = attach(frames)
        self.assertEqual(extra, [])
        self.assertEqual(rows[-1]["rgb"]["extra"], BOX)

    def test_diagnostic_rank_and_location_precede_score(self):
        row = dict(good=True, alarm=False, follow=False, current=None, boxes=[BOX])
        point = dict(box=NEAR, score=.8)
        for detail, reason in ((None, "unavailable"), (dict(grid=0), "no_box"),
                               (dict(grid=2, peak=0), "not_peak"), (dict(grid=3, peak=2), "outscored"),
                               (dict(grid=2, peak=1), "shown")):
            with self.subTest(reason=reason):
                self.assertEqual(study.classify(detail, point, row, .5), reason)
        best = dict(grid=1, peak=1)
        self.assertEqual(study.classify(best, point, row, .8), "below")
        with self.assertRaises(ValueError):
            study.classify(best, dict(point, box=FAR), row, .5)

"""Regression checks for causal smoke proposals and paired fog controls, without archives."""
from importlib.util import find_spec
from io import BytesIO
import os
from pathlib import Path
from unittest import TestCase, skipUnless
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

VISION = all(find_spec(module) for module in ("numpy", "cv2"))
FOREST = VISION and find_spec("sklearn") is not None
if VISION:
    import numpy as np
    from scripts import fire_patch_archive as archive
    from scripts import fire_patch_filters as filters
    from scripts import fire_patch_history as history
    from scripts import fire_patch_fog_source as source
    from scripts import fire_ring_replay as replay
if FOREST:
    from sklearn.ensemble import ExtraTreesClassifier, ExtraTreesRegressor
    from scripts import fire_patch_compare as compare
    from scripts import fire_patch_fit as fit
    from scripts import fire_patch_fog as fog


@skipUnless(VISION, "Needs local vision libraries")
class HistoryTests(TestCase):
    @staticmethod
    def frame(t, identity=None, camera="north", width=80):
        return history.Frame(t, identity or str(t), camera, np.zeros((60, width), np.uint8))

    def test_references_must_be_distinct_ordered_and_from_same_camera(self):
        current = self.frame(600)
        pool = [self.frame(300), self.frame(420, "one"), self.frame(480, "600"),
                self.frame(535, "one"), self.frame(545)]
        self.assertEqual([x.stamp for x in history.prior(current, pool)], [535, 300])
        for invalid in ([self.frame(601)], [current], [self.frame(540, camera="south")],
                        [self.frame(540), self.frame(480)]):
            with self.assertRaises(ValueError):
                history.prior(current, invalid)

    def test_gap_or_resolution_change_invalidates_earlier_history(self):
        for boundary in (self.frame(389), self.frame(420, width=81)):
            previous = [self.frame(300), boundary, self.frame(540)]
            self.assertEqual(history.maps(self.frame(600), previous), ("history", [], None))

    def test_failed_recent_alignment_never_uses_three_stale_matches(self):
        refs = [self.frame(t) for t in (180, 300, 420, 540)]
        with patch.object(history, "prepare", return_value=None), patch.object(
            history, "displacement", side_effect=[None] + [np.zeros(2)] * 3
        ):
            self.assertEqual(history.maps(self.frame(600), refs), ("alignment", [420, 300, 180], None))

    def test_global_exposure_is_removed_but_signed_local_changes_survive(self):
        gray = np.full(history.SIZE[::-1], 80, np.uint8)
        current = gray + 10
        current[100:110, 100:110] += 30
        current[100:110, 115:125] -= 30
        maps = history.residual(current, [gray, gray, gray + 120])
        self.assertTrue(np.all(maps[:, :, 2] == 80))
        self.assertEqual(maps[300, 300, 0], 128)
        self.assertGreater(maps[103, 103, 0], 128)
        self.assertLess(maps[103, 118, 0], 128)

    def test_archive_rejects_future_references_wrong_source_or_missing_residual(self):
        rows = [dict(watch="photo", stamp=300)]
        entry = dict(i=0, watch="photo", stamp=300, refs=[240, 120, 0], state="ready", sha="ok")
        archive.verify(rows, [entry])
        for changes in (dict(refs=[300]), dict(watch="other"), dict(sha=None), dict(i=1)):
            with self.assertRaises(ValueError):
                archive.verify(rows, [dict(entry, **changes)])

    def test_matching_rejects_dc_and_downweights_high_variance_direction(self):
        signal = np.zeros(filters.K ** 2)
        signal[:4] = [1, -1, 1, -1]
        variance = np.ones_like(signal)
        variance[:2] = 30
        for whiten in (True, False):
            banks = filters.filters([signal, -signal], np.diag(variance), whiten)
            np.testing.assert_allclose(banks[0], -banks[1], atol=1e-7)
            gain = banks[0].ravel()
            self.assertAlmostEqual(float(gain.sum()), 0, places=6)
            self.assertAlmostEqual(float(gain**2 @ (.85 * variance + .15 * variance.mean())), 1, places=6)
            self.assertEqual(bool(gain[0] < gain[2]), whiten)
        with self.assertRaises(ValueError):
            filters.filters([signal, np.ones_like(signal)], np.diag(variance), True)

    def test_match_locations_are_in_frame_and_competing_peaks_are_suppressed(self):
        scores = np.zeros((24, 40), np.float32)
        scores[0, 0], scores[10, 10], scores[10, 11], scores[18, 30] = 8, 5, 7, -3
        picked = filters.collect(scores, scores * 2, 3, 1)
        np.testing.assert_allclose(picked, [[11.5 / 40, 10.5 / 24, 4 / 40, 4 / 24, 7, 14, 3, 1]])

    def test_calibration_excludes_later_view_of_same_event_and_previous_smoke(self):
        records = [dict(event="event", stamp=t, t=t-1000, box=None) for t in range(690, 701)]
        scores = [dict(score=i / 100) for i in range(11)]
        for stamp, offset, box in [(701, -600, None), (500, -500, [0, 0, 1, 1]), (1000, 0, None)]:
            records.append(dict(event="event", stamp=stamp, t=offset, box=box))
            scores.append(dict(score=1))
        self.assertEqual(replay.threshold(scores, records), (.1, 11))
        with self.assertRaises(ValueError):
            replay.threshold(scores[1:], records[1:])


@skipUnless(FOREST, "Needs vision libraries and sklearn")
class CandidateTests(TestCase):
    def test_recheck_can_only_ignore_elapsed_time(self):
        from scripts.fire_patch_recheck import same_inputs

        row = dict(i=1, stamp=10, refs=[1, 2], watch="a", sha="c", ms=1)
        same_inputs([row], [dict(row, ms=27)])
        for change in (dict(refs=[1, 3]), dict(watch="b"), dict(sha="b"), dict(ms=-1), dict(ms=True)):
            with self.assertRaises(ValueError):
                same_inputs([row], [dict(row, **change)])
        with self.assertRaises(ValueError):
            same_inputs([row], [])

    @skipUnless(os.getenv("GA_FIRE_FOG_RESEARCH"), "Needs sealed GWFP clips")
    def test_every_original_alarm_survives_the_new_picture_check(self):
        from generic_agents.fire_visibility import inspect_frames, picture_issue
        from scripts.fire_feature_maps import checked

        folder = Path(os.environ["GA_FIRE_FOG_RESEARCH"])
        base = fog.read(folder / "fog" / "baseline.json",
                        "db9a3c6bd8393c1dc5f3dd8c8c569f383a01abeab195359902045835fa6a1f73")
        self.assertEqual(base["decoded"], fog.DECODED)
        count = lower = alarms = flagged = 0
        for job, pin in zip(fog.clips.frames(folder, fog.DECODED), base["files"], strict=True):
            entry, decoded, path, rows = job
            results = fog.read(path / "baseline.json", pin)
            self.assertEqual(results["decoded"], decoded)
            for row, score in zip(rows, results["scores"], strict=True):
                self.assertEqual(score["watch"], row["watch"])
                raw = checked(path / (str(row["i"]) + ".jpg"), row["watch"])
                view, = inspect_frames([dict(score)], [(None, raw)])
                self.assertTrue(all(view[k] == v for k, v in score.items()))
                self.assertNotIn("signal_missing", view)
                limited = picture_issue(view) == "lower"
                if limited:
                    self.assertEqual(view["visibility"], "limited")
                    if score["alarm"]:
                        self.assertEqual(entry["item"]["kind"], "fog")
                count += 1
                lower += limited
                alarms += view["alarm"]
                flagged += limited and view["alarm"]
        self.assertEqual((count, lower, alarms, flagged), (3600, 111, 27, 8))

    def test_rebuild_tree_outputs_with_missing_frame_and_first_winner_tie(self):
        a = [.4, .5, .1, .2, 0, 0, 0]
        b = [.91, .5, .2, .2, 1, 0, 1]
        c = [.5, .1, .2, .2, 1, 0, 1]
        points = np.array([a, b, c], np.float32)
        x = points[:, 2:]
        rank = ExtraTreesClassifier(n_estimators=128, random_state=7).fit(x, [0, 1, 1])
        bounds = ExtraTreesRegressor(n_estimators=128, random_state=8).fit(x, [[.2, 0, 0, 0]] * 3)
        pair = rank, bounds
        raw = BytesIO()
        np.savez(raw, **fit.forest_arrays(pair))
        samples = [points, None, points[:1]]
        actual = compare.reproduce(raw.getvalue(), samples)
        self.assertEqual(actual[0]["raw_center"], points[1, :2].tolist())
        self.assertEqual(actual[0]["box"][2], 1)
        self.assertIsNone(actual[1])
        expected = fit.proposals(pair, samples)
        self.assertTrue(compare.identical(actual, expected))
        expected[0]["box"][0] += 1e-5
        self.assertFalse(compare.identical(actual, expected))

    def test_center_coverage_is_not_a_localization_or_alert(self):
        base = dict(watch="photo", digest="raw", weak=False, alarm=False, follow=False, good=True, cue=None)
        rec = dict(i=0, watch="photo", stamp=40, state="ready")
        truth = dict(event="fire", group="cam", stamp=40, digest="raw", t=0, box=[.4, .4, .6, .6])
        pred = dict(score=.7, box=[.48, .48, .52, .52], raw_center=[.5, .5])
        pool = np.array([[.5, .5]])
        entry, = compare.measure([rec], [base], [pred], [pool], .7, [truth])
        self.assertTrue(entry["centered"] and entry["candidate"])
        self.assertFalse(entry["peak"] or entry["new"] or entry["alarm"])
        self.assertEqual(compare.extra(base, pred, .69), pred["box"])
        for changes in (dict(cue=truth["box"]), dict(alarm=True), dict(follow=True), dict(good=False)):
            self.assertIsNone(compare.extra(dict(base, **changes), pred, .69))
        with self.assertRaises(ValueError):
            compare.measure([rec], [base], [pred], [pool], .7, [dict(truth, digest="wrong")])

    def test_contact_bursts_do_not_double_count_weak_or_existing_alerts(self):
        rows = [dict(alarm=i in (0, 11), weak=i == 5, follow=False, good=True) for i in range(fog.clips.COUNT)]
        summary = fog.count(rows, [i in (0, 5, 10) for i in range(len(rows))])
        self.assertEqual((summary["original"], summary["added"], summary["total"]), (3, 1, 4))
        self.assertEqual((summary["original_bursts"], summary["bursts"], summary["alarm_bursts"]), (2, 1, 2))


@skipUnless(VISION, "Needs local vision libraries")
class FogTests(TestCase):
    def test_pairs_require_unique_clip_and_different_day_but_same_camera_direction(self):
        def clip(folder, day, part, crc, direction="East"):
            return (f"root/{folder}/202407{day:02}_Q{part}_{direction}_Green_Peak_Mobotix_Color.mp4", (30, crc))
        control = "No Fire Videos/Stationary"
        rows = [clip("Fog Videos", 1, 2, 1), clip("Fire Videos", 2, 2, 1),
                clip("Fog Videos", 5, 3, 2), clip(control, 5, 3, 3), clip(control, 6, 2, 4),
                clip(control, 7, 3, 5), clip(control, 6, 3, 6, "West")]
        (pair,) = source.select_pairs(rows[::-1])
        self.assertEqual([r["crc"] for r in pair], [2, 5])
        self.assertEqual(source.select_pairs(rows[:4]), [])

    def test_member_rejects_wrong_name_length_and_crc(self):
        buffer = BytesIO()
        payload = b"0000ftyp" + bytes(range(32))
        with ZipFile(buffer, "w", ZIP_DEFLATED) as bundle:
            bundle.writestr("fog.mp4", payload)
            info = bundle.getinfo("fog.mp4")
        data = buffer.getvalue()
        row = dict(size=len(payload), crc=info.CRC)
        self.assertEqual(source.member(data, info.filename, info.compress_size, row), payload)
        for name, length, metadata in (("wrong", info.compress_size, row),
                                       (info.filename, info.compress_size + 1, row),
                                       (info.filename, info.compress_size, dict(row, crc=0))):
            with self.assertRaises(ValueError):
                source.member(data, name, length, metadata)

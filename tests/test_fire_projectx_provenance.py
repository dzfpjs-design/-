"""Only synthetic groups, dates and geometries. No reviewer credentials or camera images."""
from copy import deepcopy
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import UUID

from scripts import fire_projectx_exposure as exposure, fire_projectx_burned as burned
from scripts import fire_projectx_relief as terrain, fire_blind_server as server
from scripts.fire_blind_compare import review_labels
from scripts.fire_projectx_review import FOLLOWUP


class Evidence(unittest.TestCase):
    def setUp(self):
        self.observation = dict(name="train_images/Two_Hills_FR-999.jpg", cell="b.png", stamp="a")
        self.clips = {"f": {"spans": [[7, 11], [15, 19]]}}
        self.names = {"f": "twohills"}

    def apply(self, times):
        index = {key: {"a": times} for key in self.clips}
        return exposure.link([self.observation], {"b.png": "a"}, self.clips, self.names, index)[0]

    def test_exact_timestamp_not_public_frame_number(self):
        for i in (7, 11, 15, 19):
            hit = self.apply([i])
            self.assertTrue(hit["within_window"])
            self.assertEqual(hit["index"], i)
        for i in (6, 12, 20):
            self.assertFalse(self.apply([i])["within_window"])

    def test_duplicate_missing_or_ambiguous_never_chosen(self):
        for times in ([], [3, 7], [7, 8]):
            self.assertIsNone(self.apply(times)["within_window"])
        self.names["other"] = "twohills"
        self.clips["other"] = dict(spans=[[0, 20]])
        self.assertIsNone(self.apply([8])["clip"])

    def test_place_alone_does_not_link(self):
        self.names["f"] += "insummer"
        self.assertIsNone(self.apply([7])["clip"])

    def test_second_reading_must_agree_and_be_complete(self):
        for readings in ({}, {"b.png": "b"}, {"b.png": "a", "c.png": "b"}):
            with self.assertRaises(ValueError):
                exposure.link([self.observation], readings, {}, {}, {})

    def test_sibling_view_protects_whole_event(self):
        groups = [dict(group="g", clips=["1", "2", "3"], perimeter=False, review_first=["1"]),
                  dict(group="h", clips=["4"], perimeter=True, review_first=[])]
        file = "val_images/other_SS10.jpg"
        flags = exposure.classify(groups, {"1":"unseen", "2":"alt", "3":"alt", "4":"other"},
                                  {"alt":["train_images/alt_FR-0.jpg"]}, {file})
        self.assertEqual(flags["g"]["public_train"], 1)
        self.assertEqual(flags["g"]["eligibility"], "hold")
        self.assertEqual(flags["h"]["eligibility"], "unknown")
        self.assertIsNone(flags["h"]["independent"])
        self.assertEqual(exposure.original(file), "other")

    def test_paths_are_never_titles(self):
        for path in ("val_images/../a.jpg", "/a.jpg", "train_images/one.png"):
            with self.assertRaises(ValueError):
                exposure.original(path)


class Boundaries(unittest.TestCase):
    def setUp(self):
        self.row = dict(pair=dict(id=3, fpa="a"), state="NV", name="Hill",
                        irwin=str(UUID(int=7)), local="2018-06-20T23:30:00-07:00")
        self.agency = dict(fod_id=3, fpa_id="a", mtbs_id="NV1")
        self.mapping = dict(fire_id="NV1", fire_type="Wildfire", fire_name="HILL",
                            map_prog="MTBS", ig_date=20180620, irwinid="{%s}" % UUID(int=7))

    def test_two_ids_and_local_day(self):
        self.assertEqual(burned.match(self.row, self.agency, [self.mapping]), self.mapping)
        for altered in [dict(irwinid=str(UUID(int=8))), dict(ig_date=20180621),
                        dict(fire_id="NV2"), dict(fire_type="Prescribed Fire")]:
            with self.assertRaises(ValueError):
                burned.match(self.row, self.agency, [dict(self.mapping, **altered)])
        with self.assertRaises(ValueError):
            burned.match(self.row, self.agency, [self.mapping, self.mapping])

    def test_missing_keys_do_not_link_on_title(self):
        data = dict(self.agency, mtbs_id=None)
        self.assertIsNone(burned.match(self.row, data, [dict(self.mapping, irwinid=None)]))

    def test_only_numeric_coordinate_noise_is_tolerated(self):
        props = dict(longitude=-120.0, acres=1.0)
        self.assertTrue(burned.same_attributes(dict(props, longitude=-120.00000000000001), props))
        for key in ("longitude", "acres"):
            self.assertFalse(burned.same_attributes(dict(props, **{key: props[key]+0.001}), props))
        self.assertFalse(burned.same_attributes(dict(props, acres=1.00000000000001), props))

    @unittest.skipUnless(find_spec("shapely") and find_spec("pyproj"), "geospatial dependencies")
    def test_hole_and_edge_are_not_inside(self):
        ring = [[-120, 39], [-119, 39], [-119, 40], [-120, 40], [-120, 39]]
        hole = [[-119.6,39.4], [-119.6,39.6], [-119.4,39.6], [-119.4,39.4], [-119.6,39.4]]
        geometry = dict(type="Polygon", coordinates=[ring, hole])
        self.assertEqual(burned.relation(geometry, -119.5, 39.5)["position"], "outside")
        self.assertEqual(burned.relation(geometry, -119.8, 39.5)["position"], "inside")
        self.assertEqual(burned.relation(geometry, -120, 39)["position"], "boundary")

    def test_ambiguous_station_does_not_choose_first(self):
        row = dict(clip="f", group="g", title_alias="", confirmed_identity=False)
        other = dict(title_alias="jacks", station_yx=[41.5, -116.0],
                     public_records=[dict(attributes=dict(Location="A"))])
        rows = [row, dict(other,clip="1"), dict(other,clip="2")]
        labels = [dict(clip=k, group="g", source="s", display_alias="Jacks") for k in ("f","1","2")]
        batch = dict(f=dict(group="g", source="s"))
        self.assertEqual(len(list(terrain.candidates(rows, labels, batch))), 1)
        rows[-1]["station_yx"] = [41.49, -116.0]
        with self.assertRaises(ValueError):
            list(terrain.candidates(rows, labels, batch))


class Custody(unittest.TestCase):
    def setUp(self):
        base = dict(acceptance=False, field_evidence=False, training=False)
        self.snapshot = dict(views=FOLLOWUP, allow_model_access=False, independent_fires=None,
                             cases=[dict(source_sha256="A"), dict(source_sha256="B")], **base)
        clip = dict(group="g", same_display=2, within_window=1)
        family = dict(public_train=2, public_validation=1, prior_validation=1,
                      members=["1","2"], eligibility="hold")
        self.source = dict(windows=exposure.PLAN, families={"g":family},
                           clips={"1":dict(clip,source="B"), "2":dict(clip,source="A")}, **base)
        self.relief = dict(plan=exposure.PLAN, results={"1":{"group":"g", "code":"right"},
                                                      "2":{"group":"g", "code":"left"}}, **base)
        self.shape = dict(groups={}, **base)

    def combine(self):
        return exposure.combine(self.snapshot, self.source, self.relief, self.shape)

    def test_source_identity_not_review_order_and_stays_sealed(self):
        prior = deepcopy(self.snapshot)
        result = self.combine()
        self.assertEqual(self.snapshot, prior)
        self.assertEqual(result["cases"][0]["provenance"]["terrain_hypothesis"]["code"], "left")
        self.assertIsNone(result["cases"][1]["provenance"]["mapped_boundary"])
        self.assertFalse(result["cases"][0]["provenance"]["training_history_verified"])
        with self.assertRaisesRegex(ValueError, "Review-only"):
            review_labels(result)

    def test_mixed_batches_or_changed_eligibility_rejected(self):
        for obj, field, value in [(self.snapshot,"allow_model_access",True),
                                  (self.source,"training",True),
                                  (self.snapshot["cases"][0],"source_sha256","B"),
                                  (self.relief["results"]["1"],"group","new")]:
            old = obj[field]
            obj[field] = value
            with self.assertRaises(ValueError):
                self.combine()
            obj[field] = old

    def test_truncated_evidence_is_not_skipped(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder/"时标").mkdir(mode=0o700)
            (folder/"时标/overlap.json").write_bytes(b"{}")
            with self.assertRaises(ValueError):
                exposure.append_evidence(self.snapshot, folder)

    def test_supplement_keeps_unknowns_and_cannot_recycle_a_previous_group(self):
        from scripts.fire_projectx_review import SUPPLEMENT

        self.snapshot["views"] = SUPPLEMENT
        self.relief["plan"] = exposure.EXTRA_PLAN
        self.source["families"]["g"].update(eligibility="unknown", public_train=0,
                                            public_validation=0, prior_validation=0)
        supplement = dict(clips=self.source["clips"], exposure=exposure.EXPOSURE,
                          allow_model_access=False)
        self.source["clips"] = {"3": dict(group="h")}
        args = self.snapshot, self.source, self.relief, self.shape, supplement
        result = exposure.combine(*args)
        self.assertIsNone(result["cases"][0]["provenance"]["within_window"])
        self.source["clips"]["3"]["group"] = "g"
        with self.assertRaises(ValueError):
            exposure.combine(*args)

    def test_evidence_never_available_in_reviewer_server(self):
        for args in (["serve","--collection","projectx-followup"], ["export","--collection","projectx"]):
            with patch("sys.argv", ["review", *args, "--root", ".", "--provenance","."]), \
                    patch("sys.stderr"), self.assertRaises(SystemExit):
                server.main()



class AdditionalTelemetry(unittest.TestCase):
    def test_unreadable_punctuation_reread_is_not_permission_to_replace_time(self):
        from scripts.fire_projectx_supplement import confirm

        expected = "2019-08-15T11:05:13.560"
        correct = "2019/08/15 11:05:13.56"
        confirm(expected, correct)
        confirm(expected, "2019/08/15 11:05:13:56", correct)
        for text, retry in (("2019/08/15 11:05:13.55", correct), ("-", None),
                            (correct, "2019/08/15 11:05:13.57")):
            with self.assertRaises(ValueError):
                confirm(expected, text, retry)

    def test_device_transcript_must_be_well_formed(self):
        from scripts.fire_projectx_supplement import position, transcript

        text = "Axis-Peak X:-123.45 Y:+0.06 Z:1.0"
        self.assertEqual(position(text), ("Axis-Peak", (-123.45, .06, 1.0)))
        for bad in (text.split(" ", 1)[1], "Axis-Peak", text.replace("1.0", "0.0")):
            with self.assertRaises(ValueError):
                position(bad)
        with self.assertRaises(ValueError):
            transcript(['["a.png","same"]', '["a.png","same"]'])

    @unittest.skipUnless(find_spec("numpy"), "offline clock decoder")
    def test_moving_prefix_and_long_clock_gap_break_the_window(self):
        import numpy as np
        from scripts.fire_projectx_supplement import screen

        from scripts.fire_projectx_followup_clock import BAND_HEIGHT
        a = np.zeros((BAND_HEIGHT, 1920), dtype=np.uint8)
        b = a.copy()
        b[:, :20] = 250
        source = dict(style=(10,12,19), frames=[[0,0,"2018-05-09T12:17:00.000",701],
                                                [1,1,"2018-05-09T12:17:05.000",701]])
        for pixels, gap in ((b, "05.000"), (a, "05.010")):
            source["frames"][1][2] = "2018-05-09T12:17:" + gap
            with patch("scripts.fire_projectx_supplement.strips", return_value=[(0,a),(1,pixels)]), \
                    patch("scripts.fire_projectx_supplement.proof"), self.assertRaises(ValueError):
                screen(0, b"", source, 0, 1, Path("."))

    def test_unverified_supplement_manifest_rejected(self):
        from scripts.fire_projectx_review import load_supplement
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder/"views.json").write_text("{}")
            with self.assertRaises(ValueError):
                load_supplement(folder, bytes(32))

"""Extra views can quarantine more cases, but cannot create a blind success."""
import os
from pathlib import Path
from unittest import TestCase, skipUnless
from unittest.mock import patch
from scripts import fire_opened_crosscheck as cross, fire_second_angles as views
from scripts import fire_incident_units as units
from scripts.fire_blind_infer import digest
from tests import test_fire_incident_units as base


class OtherView(TestCase):
    def test_strictly_better_across_all_scenarios(self):
        rows = [dict(index=2,low=100,others=[dict(high=100),dict(high=50),dict(high=101)])]
        self.assertEqual(list(views.options(rows)),[(2,dict(high=50),[50])])

    def test_shared_unselected_fire_joins_original_groups(self):
        events = [dict(irwin=a,day=b) for a,b in zip("abc",("01","02","03"))]
        pack = dict(events=events,blocks=dict(a="01",b="02",c="03"),flags=[],linked=[],
                    contexts={k:dict(other=[]) for k in "abc"})
        result,links = views.regroup(pack,[(k,dict(other=[dict(id="extra")])) for k in "ac"])
        self.assertEqual(result,dict(a="01",b="02",c="01"))
        self.assertEqual(len(links),1)
        self.assertFalse(pack["contexts"]["c"]["other"])

    def test_station_time_collision_is_rejected(self):
        keys = set()
        times = list(range(180))
        self.assertTrue(views.exposures(keys,"N",times,{("n","1970-01-01")}))
        with self.assertRaises(ValueError):
            views.exposures(keys,"N",times, set())

    def test_supplemental_training_usage_excludes_connected_groups(self):
        f = base.IncidentTests()
        self.addCleanup(f.doCleanups)
        f.fixture()
        cases = f.review["cases"]
        parent = cases[0]["source_sha256"]
        before = f.report()
        meta = {c["source_sha256"]:dict(old=c["group"],block="joined",identity=base.B,station="s",
                                       others=set(),unplaced=set())
                for c in cases}
        extra = [(parent,digest("second"),{("west","1970-01-01")})]
        with patch.object(views,"dependency_index",return_value=(meta,extra)):
            self.assertFalse(cross.dependencies(None,cases,f.used,f.known,f.rows,f.links))
            f.used["development"][0]["source_sha256"] = digest("second")
            quarantine = cross.dependencies(None,cases,f.used,f.known,f.rows,f.links)
            self.assertEqual(quarantine,set(meta))
            out = units.join(f.review,f.score,f.links,f.rows,base.FIRES,f.used,f.known,
                             quarantined_sources=quarantine)
            self.assertEqual(out["events"].keys(),before["events"].keys())
            for event in out["events"].values():
                self.assertIn("dependency_overlap",event["blockers"])
            f.used["development"][0]["source_sha256"] = digest("old")
            f.used["development"][0]["camera"] = "west"
            self.assertEqual(cross.dependencies(None,cases,f.used,f.known,f.rows,f.links),set(meta))
            with self.assertRaises(ValueError):
                cross.dependencies(None,cases[1:],f.used,f.known,f.rows,f.links)

    def test_reviewer_corrections_and_secondary_fires_cross_block_boundaries(self):
        f = base.IncidentTests()
        self.addCleanup(f.doCleanups)
        f.fixture()
        cases = f.review["cases"]
        by_id = {k:v["source_sha256"] for k,v in f.links.items()}
        x,y,z = (by_id[k] for k in (base.X,base.Y,base.Z))
        # The archive joins Y to Z. A later independent review links X to Y.
        meta = {c["source_sha256"]:dict(old=c["group"],block="one" if c["id"]==base.X else "two",
                station=c["id"],identity=base.A if c["id"]==base.X else base.B,
                others=set(),unplaced=set()) for c in cases}
        def excluded():
            return cross.dependencies(None,cases,f.used,f.known,f.rows,f.links)
        with patch.object(views,"dependency_index",return_value=(meta,[])):
            self.assertEqual(excluded(),set())
            meta[z]["others"].add(base.C)
            self.assertEqual(excluded(),{x,y,z})
            meta[z]["others"].clear()
            meta[y]["unplaced"].add(base.C)
            self.assertEqual(excluded(),{x,y,z})
            meta[y]["unplaced"].clear()
            f.known[2].add(units.exposure(f.links[base.X]))
            self.assertEqual(excluded(),{x,y,z})
            f.known[2].clear()
            f.links[base.X]["irwin"] = base.C
            self.assertEqual(excluded(),{x,y,z})
            f.links[base.Y]["irwin"] = base.B
            self.assertEqual(excluded(),{x})

    @skipUnless(os.getenv("GA_FIRE_OPENED_ROOT"),"Needs sealed source receipts")
    def test_real_records_without_images_or_predictions(self):
        parents,extra = views.dependency_index(Path(os.environ["GA_FIRE_OPENED_ROOT"]))
        self.assertEqual(len(extra),13)
        self.assertEqual(len({x[0] for x in extra}),7)
        self.assertEqual(len({x[1] for x in extra}),13)
        before,after = {},{}
        for k,v in parents.items():
            before.setdefault(v["old"],set()).add(k)
            after.setdefault(v["block"],set()).add(k)
        self.assertEqual((len(before),len(after)),(41,40))
        self.assertTrue(all(any(a<=b for b in after.values()) for a in before.values()))
        self.assertEqual([len(a) for a in after.values() if a not in before.values()],[9])

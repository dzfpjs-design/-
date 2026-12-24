from unittest import TestCase
import unittest

from scripts import fire_cohort_land as land


class Cover(TestCase):
    def test_time_distance_name_and_scope_remain_separate(self):
        from types import SimpleNamespace
        toy = SimpleNamespace(inv=lambda lon1,lat1,lon2,lat2:(0,0,lon2))
        event = dict(irwin="x",lat=0,lon=0,reported=0)
        row = dict(Started="1970-01-01T00:15:00Z",Latitude=0,Longitude=2000,Name="Test Fire",UniqueId=1)
        data = [row, dict(row,Longitude=2001), dict(row,Started="1970-01-01T00:15:01Z"),
                dict(row,Name="Different",Longitude=12,UniqueId=2)]
        matches = land.corroboration(toy,event,{"x":"TEST"},data)["candidates"]
        self.assertEqual([(x["id"],x["same_name"]) for x in matches],[(1,True),(2,False)])
        self.assertFalse(land.corroboration(toy,event,{},[row])["candidates"][0]["same_name"])

    def test_shared_clips_competing_locations_and_outside_views_remain_ambiguous(self):
        stable = dict(outside=False, initial={"250":{"10":1}}, mapped={"250":{"10":1}},
                      state={"candidates":[]},metres=0)
        locations = {"here":stable, "there":dict(stable,outside=True)}
        def tag(ids, near=None, missing=None):
            cues = {i:dict(context=dict(other=near or [], unplaced=missing or [])) for i in ids}
            return land.groups(land.classify_window(ids,cues,locations))["both"]
        self.assertEqual(tag(["here"]),"10")
        for result in (tag(["here","there"]),tag(["here"],["x"]),
                       tag(["here"],missing=["x"]),tag(["there"])):
            self.assertEqual(result,"ambiguous")
        stable["metres"] = 250.01
        self.assertEqual(tag(["here"]),"ambiguous")
        stable["metres"] = 30
        stable["state"]["candidates"].append(dict(same_name=True,metres=880))
        self.assertEqual(tag(["here"]),"ambiguous")
        stable["state"]["candidates"][0]["metres"] = 172
        self.assertEqual(tag(["here"]),"10")
        stable["state"]["candidates"][0]["same_name"] = False
        self.assertEqual(tag(["here"]),"ambiguous")

    def test_strata_keep_location_disagreement_and_unknown_reviews(self):
        def view(a,b):
            return {"initial":{"250":a}, "mapped":{"250":b}}
        tree, grass = {"10": 40,"30": 35,"20":25}, {"30":10}
        slots = {"x":view(tree,tree), "y":view(tree,grass), "z":view(grass,{"0":5,"30":5})}
        data = dict(clips=slots, cover_year=2021)
        self.assertEqual(land.strata(data)["views"]["both"],{"10":1,"different":1,"unknown":1})
        review = dict(cases=[dict(id=k,source_sha256=k,answer=dict(verdict="uncertain")) for k in slots])
        scored = dict(details={},mode="reviewed",acceptance=False)
        summary = land.strata(data,review=review,scored=scored)
        self.assertEqual(summary["by_cover"]["10"]["status"],{"uncertain":1})
        self.assertEqual(summary["by_cover"]["different"]["all"]["units"],0)
        review["cases"].pop()
        with self.assertRaises(ValueError):
            land.strata(data,review=review,scored=scored)

    def test_unknown_land_cover_is_not_a_negative(self):
        self.assertEqual(land.majority({"10":3,"0":1,"30":3}), "unknown")
        self.assertEqual(land.majority({"10":3,"0":1,"30":2}), "tree")
        self.assertEqual(land.majority({"10":3,"0":1,"30":5}), "other")
        self.assertEqual(land.majority({"0":17}), "unknown")

    def test_map_location_may_differ_without_replacing_the_initial_coordinates(self):
        uid = "12345678-1234-1234-1234-123456789012"
        source = dict(lat=35, lon=-118, irwin=uid, official_id="ABC", reported=1100)
        attrs = dict(IrwinID=uid, UniqueFireIdentifier="ABC", FireDiscoveryDateTime=1100000,
                     InitialLatitude=35, InitialLongitude=-118, IsValid=1, IsQuarantined=0,
                     CpxID=None, IsCpxChild=0)
        record = dict(attributes=attrs, geometry=dict(x=-119,y=36))
        self.assertFalse(land.location_conflict(source,record))
        for change in (dict(InitialLatitude=35.1), dict(FireDiscoveryDateTime=1101000),
                       dict(IsValid=0), dict(IsCpxChild=1), dict(IsQuarantined=1)):
            self.assertTrue(land.location_conflict(source,dict(attributes=attrs | change)))

    def test_negative_longitude_and_cross_tile_counts(self):
        try:
            import numpy as np
            import pyproj
            import rasterio
        except ImportError as error:
            raise unittest.SkipTest("Requires offline land-cover packages") from error

        class Tile:
            def __init__(self, value):
                self.value = value

            def read(self, band, window):
                assert 0 <= window.col_off <= 36000-window.width
                assert 0 <= window.row_off <= 36000-window.height
                return np.full((window.height,window.width), self.value, dtype="uint8")

        layers = {(x,y):Tile(t) for x,t in [(-123,10),(-120,20)] for y in (30,33)}
        profile = land.profile(layers,pyproj.Geod(ellps="WGS84"), -120,33)
        for radius,n in profile.items():
            self.assertAlmostEqual(n["10"],n["20"],delta=2)
            self.assertGreater(sum(n.values()),0)
        self.assertGreater(sum(profile["500"].values()),sum(profile["250"].values()))
        self.assertGreater(sum(profile["250"].values()),sum(profile["100"].values()))

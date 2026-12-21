"""No held-out imagery. Check surface sampling and height sensitivity independently."""
import json
from importlib.util import find_spec
import os
from pathlib import Path
from unittest import TestCase, skipUnless

from scripts import fire_camera_relief as terrain, fire_relief_views as views

NP = find_spec("numpy")
GEO = NP and find_spec("pyproj") and find_spec("rasterio")


@skipUnless(NP, "Needs a numerical runtime")
class SightLine(TestCase):
    def test_midpoint_block_and_shift(self):
        import numpy as np
        # Flat nominal surface at 100, 30 m ridge in the middle, 10 m eye height.
        z = np.array([100.,130.,100.])
        height,station = terrain.minimum(z,1000,10,1e22)
        self.assertAlmostEqual(height,50)
        self.assertEqual(station,500)
        self.assertAlmostEqual(terrain.minimum(z,1000,30,1e22)[0],30)
        self.assertEqual(terrain.minimum(z,1000,70,1e22),(0.,None))
        self.assertEqual(terrain.minimum(z+3000,1000,10,1e22),(height,station))

    def test_earth_curvature_and_near_obstacle(self):
        import numpy as np
        z = np.array([0.,20.,0.,0.,0.])
        high,where = terrain.minimum(z,40000,10,terrain.RADIUS)
        self.assertAlmostEqual(high,50+40000*30000/(2*terrain.RADIUS))
        self.assertEqual(where,10000)
        self.assertLess(terrain.minimum(z,40000,10,terrain.RADIUS*4/3)[0],high)
        for bad in [np.array([1,2]),np.array([100.,np.nan,100.])]:
            with self.assertRaises(ValueError):
                terrain.minimum(bad,1000,10,terrain.RADIUS)

    def test_four_tile_boundary_and_negative_longitudes(self):
        import numpy as np
        n = terrain.GRID
        class Synthetic(terrain.Surface):
            def __init__(self):
                pass
            def tile(self,sy,wx):
                class Grid:
                    def __getitem__(self,indices):
                        y,x = indices
                        assert (x>=0).all() and (x<n).all() and (y>=0).all() and (y<n).all()
                        return (wx+118)*n+x+2*((sy-33)*n-y)
                return Grid()
        a = np.array([-1.2,-.5,0,.3,1.6])
        b = np.array([.5,-.3,0,-.7,1.])
        np.testing.assert_allclose(Synthetic().heights(-118+a/n,34+b/n),a+2*b,atol=1e-8)

    def test_equal_height_is_not_counted_as_intersection(self):
        rows = [dict(low=x,high=y,at_15m=(x+y)/2,other_registered=True)
                for x,y in [(50,50),(50,51),(51,55)]]
        self.assertEqual(terrain.summarize(rows)[50],
                         dict(blocked=1,no_intersection=1,sensitive=1,center_blocked=2,blocked_with_other=1))


@skipUnless(GEO and os.getenv("GA_FIRE_RELIEF"), "Needs private elevation cells")
class SourceCheck(TestCase):
    def test_native_grid_read_and_single_points(self):
        import numpy as np
        import rasterio
        root = Path(os.environ["GA_FIRE_RELIEF"])/"高程"
        surface = terrain.Surface(root)
        for name in sorted(surface.pins):
            with rasterio.open(root/name) as f:
                a,b = f.xy([33,127,721,1277,3389],[34,66,432,1234,3054])
                truth = np.array([float(z[0]) for z in f.sample(zip(a,b))])
                np.testing.assert_allclose(surface.heights(np.array(a),np.array(b)),truth,atol=1e-5)

    def test_same_input_order_and_only_more_conservative_extrema(self):
        d = Path(os.environ["GA_FIRE_RELIEF"])/"通视"
        rows = json.loads(terrain.read(d/"profiles.json",views.RELIEF))["rows"]
        expanded = json.loads((d/"views.json").read_bytes())["rows"]
        self.assertEqual(len(rows),113)
        self.assertEqual(len(expanded),len(rows))
        for i,(a,b) in enumerate(zip(rows,expanded)):
            self.assertEqual((a["index"],b["index"]),(i,i))
            self.assertTrue(b["low"]<=a["low"]<=a["at_15m"]<=a["high"]<=b["high"])

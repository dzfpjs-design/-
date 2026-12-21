"""Never turn a historical mask or a missing neighbourhood into a no-fire verdict."""
from importlib.util import find_spec
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

READY=all(find_spec(x) for x in ('shapely','numpy','rasterio'))
if READY:
    from scripts import fire_nsw_surface as source
    from scripts import fire_nsw_surface_replay as replay
    from scripts import fire_nsw_surface_review as review
    from scripts.fire_occurrence_source import verified_json


@skipUnless(READY,'Geospatial runtime required')
class Surface(TestCase):
    def test_sparse_observations_and_distinct_dates(self):
        self.assertEqual(source.status(100,89,89,2)['water'],'incomplete')
        self.assertEqual(source.status(100,90,45,0)['water'],'majority')
        self.assertEqual(source.status(100,90,44,0)['water'],'partial')
        self.assertFalse(source.status(100,90,44,1)['exclude'])
        self.assertTrue(source.status(100,90,44,2)['exclude'])
        for args in [(0,0,0,0),(20,21,8,2),(20,19,20,0),(20,9,2,-1)]:
            with self.assertRaises(ValueError):
                source.status(*args)

    def test_never_remove_center_or_nearest_ring(self):
        cells=[source.status(100,100,99,2)]*441
        affected=replay.masks(cells,(3500,4160))
        self.assertEqual(len(affected),432)
        self.assertNotIn((3500,4160),affected)
        self.assertNotIn((3501,4159),affected)
        self.assertIn((3500,4162),affected)
        cells[0]=cells[0] | dict(exclude=False)
        with self.assertRaises(ValueError):
            replay.masks(cells,(3500,4160))

    def test_mosaic_seams_unknown_values_and_missing_tile(self):
        import numpy as np
        class Tile:
            def __init__(self,n):
                self.n=n

            def read(self,i,window):
                return np.full((window.height,window.width),self.n,dtype=np.uint8)
        tiles={k:Tile(v) for k,v in zip(source.TILES,[0,20,100,255],strict=True)}
        def read():
            return source.rectangle(tiles,39999,39999,40001,40001).tolist()
        self.assertEqual(read(),[[0,100],[20,255]])
        del tiles[150,-30]
        with self.assertRaises(ValueError):
            read()

    def test_changed_tile_is_not_replaced(self):
        with TemporaryDirectory() as temp,patch('urllib.request.urlopen') as request:
            path=Path(temp)/source.name(next(iter(source.TILES)))
            path.write_bytes(b'damaged')
            with self.assertRaises(ValueError):
                source.acquire(Path(temp))
            request.assert_not_called()
            self.assertEqual(path.read_bytes(),b'damaged')

    @skipUnless(os.getenv('GA_NSW_SURFACE'),'Existing satellite study required')
    def test_frozen_results_rejoin_the_original_panels(self):
        folder=Path(os.environ['GA_NSW_SURFACE'])
        data=verified_json(folder/'comparison.json',review.REPORT)
        manifest=verified_json(folder/'surface.json',replay.SOURCE)
        self.assertEqual(len(manifest['pages']),317)
        self.assertEqual(data['counts']['wildfire']['transitions']['repeat'],
                         {'True-True':19,'False-False':72})
        self.assertEqual(data['clear_missed']['changed'],4)
        self.assertEqual(data['counts']['control']['transitions']['repeat']['False-None'],1)
        rows=[dict(key=k,current=v['current'],cloud=True,observed_at=v['current']['observed_at'],**v['before'])
              for k,v in data['records'].items()]
        overlay=list(review.layers(folder,rows,review.MASKS))
        self.assertEqual(sum(220 in r['surface']['water'] for r in overlay),17)
        self.assertEqual(sum(r['surface']['changed'] for r in overlay),30)
        self.assertTrue(all('surface' not in r for r in rows))
        rows[0]['observed_at']='changed'
        with self.assertRaises(ValueError):
            list(review.layers(folder,rows,review.MASKS))

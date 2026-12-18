"""Verify native smoke crops, time order and separation of training annotations."""
from importlib.util import find_spec
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

READY = all(find_spec(k) for k in ('torch','numpy','cv2','PIL'))
if READY:
    import cv2
    import numpy as np
    from scripts import fire_sprout_frames as crops
    from scripts.fire_onset import fingerprint, read


BOX = [.49,.49,.51,.51]


@unittest.skipUnless(READY, 'Local vision environment required')
class CropSources(unittest.TestCase):
    def test_reserved_station_excludes_other_views_of_the_same_event_day(self):
        def label(key, site, day, t=0, box=BOX):
            return dict(digest=key,site=site,event=day,t=t,box=box)
        tags = [label('other','north',1),label('held',crops.native.HOLD[0],1),
                label('positive','north',2),label('pre','north',2,-60),
                label('unmarked','north',2,60,None)]
        with patch.object(crops.clips.maps,'manifest',return_value=tags):
            self.assertEqual(crops.fitting_labels(None),{'positive':BOX})

    def test_guidance_is_reproducible_and_contains_the_edge_target(self):
        box = [0.,.93,.02,1.]
        rects = crops.guided(box,2048,1536,'1'*64)
        self.assertEqual(rects,crops.guided(box,2048,1536,'1'*64))
        self.assertEqual(len(rects),4)
        for region in rects:
            x,y,w,h = region['rect']
            self.assertTrue(x<=box[0]<box[2]<=x+w and y<=box[1]<box[3]<=y+h)
            self.assertAlmostEqual(w*2048,h*1536)
            self.assertGreaterEqual(w*2048,crops.EDGE)

    def test_series_takes_only_current_and_causal_references_in_order(self):
        part = 'fresh'
        rows = [dict(group='north',stamp=n*60,digest=str(n)) for n in range(7)]
        entries = [dict(refs=[]) for _ in range(5)]
        entries.extend(dict(refs=[str(i) for i in range(k,k+5)]) for k in (0,1))
        detections = [dict(**r,boxes=[]) for r in rows]
        with TemporaryDirectory() as d, patch.object(crops,'fitting_labels') as labels, \
                patch.object(crops.clips,'dataset',return_value=(None,rows)), \
                patch.object(crops.clips,'read',return_value=(rows,entries)):
            root = Path(d)
            source = crops.seal(root/crops.clips.HOME/part/'index.json',entries)
            file = root/crops.NATIVE/'detector'/f'{part}.json'
            def packets(items):
                pin = crops.seal(file,dict(part=part,rows=items))
                spec = dict(sources={part:source},detector={part:pin})
                return crops.series(root,part,spec)[2]
            feed = packets(detections)
            labels.assert_not_called()
            self.assertTrue(all(p[-1] is None for p in feed))
            self.assertEqual(feed[4][1],[])
            self.assertEqual(feed[5][1],['5','4','2','0'])
            self.assertEqual(feed[6][1],['6','5','3','1'])
            for changed in (detections[::-1],detections[:-1],
                            [dict(detections[0],group='south'),*detections[1:]]):
                file.unlink()
                with self.assertRaises(ValueError):
                    packets(changed)

    def test_bad_detector_extents_do_not_produce_patches(self):
        frames = [np.zeros((320,480),np.uint8)]*4
        for box in ([.3,.5,.1,.6],[-.01,0,.2,.2],[0,0,float('nan'),.1]):
            with self.assertRaises(ValueError):
                crops.anchors(frames,[(.9,box)])
        self.assertEqual(crops.anchors(frames,[]),[])

    def test_truncated_native_crop_never_wraps_to_opposite_edge(self):
        frame = np.tile(np.arange(240,dtype=np.uint8),(240,1))
        rect = crops.window(0.,120.,crops.EDGE,240,240)
        tile = crops.raster([frame]*4,rect)
        self.assertTrue((tile[:,:,:crops.EDGE//2]==0).all())
        self.assertEqual(tile[0,0,-1],crops.EDGE//2-1)


@unittest.skipUnless(READY, 'Local vision environment required')
class CropPackets(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.src = Path(temp.name).resolve()
        self.dest = self.src/crops.HOME
        self.lookup = {}
        for level in (181,135,73,21):
            data = cv2.imencode('.png',np.full((240,320),level,np.uint8))[1].tobytes()
            key = fingerprint(data)
            (self.src/key).write_bytes(data)
            self.lookup[key] = dict(digest=key,file=key,size=[320,240])
        self.keys = list(self.lookup)
        self.frames = [(self.lookup[self.keys[1]],[],[],None),
                       (self.lookup[self.keys[0]],self.keys,[(.65,BOX)],None)]
        self.order = [r['digest'] for r,*_ in self.frames]
        self.path = self.dest/'fresh/00000.json'

    def make(self,part='fresh',plan='p'):
        with patch.object(crops.camera,'align',side_effect=lambda images:images):
            return crops.chunk(self.src,self.lookup,self.frames,part,self.dest,0,plan)

    def test_guided_regions_require_train_split_for_writing_and_reading(self):
        self.frames[-1] = (*self.frames[-1][:3],BOX)
        for part in ('fresh','valid','ridge'):
            with self.assertRaises(ValueError):
                self.make(part)
        pin = self.make('train')
        name = self.dest/'train/00000.json'
        packet = read(name,pin)
        self.assertEqual(sum(r['kind']=='label' for r in packet['rows'][1]['regions']),4)
        # Even if a labeled training packet is rehashed as a replay it must fail.
        renamed = crops.seal(self.path,dict(packet,part='fresh'))
        self.path.with_suffix('.bin').write_bytes(name.with_suffix('.bin').read_bytes())
        with self.assertRaises(ValueError):
            crops.unpack(self.path,renamed,self.order,'p','fresh',0)

    def test_rerun_reuses_verified_crops_and_rejects_corruption(self):
        pin = self.make()
        rows, tiles = crops.unpack(self.path,pin,self.order,'p','fresh',0)
        self.assertEqual([i['state'] for i in rows],['history','ok'])
        self.assertEqual(tiles.shape,(1,4,crops.EDGE,crops.EDGE))
        self.assertEqual(tiles[0,:,0,0].tolist(),[181,135,73,21])
        with patch.object(crops,'raster',side_effect=AssertionError('unexpected regeneration')):
            self.assertEqual(pin,self.make())
        with self.assertRaises(ValueError):
            self.make(plan='different')
        with self.assertRaises(ValueError):
            crops.unpack(self.path,pin,self.order[::-1],'p','fresh',0)
        binary = self.path.with_suffix('.bin')
        raw = binary.read_bytes()
        for damaged in (raw[:-1],b'!'+raw[1:]):
            binary.write_bytes(damaged)
            with self.assertRaises(ValueError):
                self.make()
            self.assertEqual(binary.read_bytes(),damaged)

    def test_complete_tile_removal_fails_even_after_rehashing(self):
        pin = self.make()
        packet = read(self.path,pin)
        self.path.unlink()
        self.path.with_suffix('.bin').write_bytes(b'')
        updated = crops.seal(self.path,dict(packet,data=fingerprint(b'')))
        with self.assertRaises(ValueError):
            crops.unpack(self.path,updated,self.order,'p','fresh',0)

    def test_recovery_after_binary_write_before_metadata_commit(self):
        pin = self.make()
        self.path.unlink()
        self.assertEqual(self.make(),pin)
        self.path.unlink()
        self.path.with_suffix('.bin').write_bytes(b'partial')
        with self.assertRaises(ValueError):
            self.make()
        self.assertFalse(self.path.exists())

    def test_truncated_chunk_list_does_not_shorten_the_evaluation(self):
        pin = crops.seal(self.path.parent/'index.json',dict(plan='p',part='fresh',chunks=[]))
        with patch.object(crops,'series',return_value=(None,None,self.frames)):
            with self.assertRaises(ValueError):
                list(crops.read_batches(self.src,'fresh',{},'p',pin))

    def test_failed_alignment_remains_present_without_guided_pixels(self):
        with patch.object(crops.camera,'align',return_value=None):
            pin = crops.chunk(self.src,self.lookup,self.frames,'fresh',self.dest,0,'p')
        rows, tiles = crops.unpack(self.path,pin,self.order,'p','fresh',0)
        self.assertEqual([i['state'] for i in rows],['history','unstable'])
        self.assertEqual(len(tiles),0)


@unittest.skipUnless(READY and os.getenv('GA_SPROUT_ROOT'),'Private archived development frames required')
class ArchivedCrops(unittest.TestCase):
    def test_only_eligible_training_metadata_has_guided_regions(self):
        root = Path(os.environ['GA_SPROUT_ROOT']).resolve()
        folder = root/crops.HOME
        plan = fingerprint((folder/'crops.json').read_bytes())
        eligible = crops.fitting_labels(root)
        for part, expected in [('train',2826),('valid',176),('ridge',360)]:
            index = read(folder/part/'index.json')
            self.assertEqual((index['plan'],index['part']),(plan,part))
            rows = []
            for i,pin in enumerate(index['chunks']):
                payload = read(folder/part/f'{i*crops.BLOCK:05d}.json',pin)
                self.assertEqual((payload['plan'],payload['part'],payload['start']),(plan,part,i*crops.BLOCK))
                rows.extend(payload['rows'])
            self.assertEqual(len(rows),expected)
            self.assertEqual(len({r['key'] for r in rows}),expected)
            guided = 0
            for row in rows:
                count = sum(r['kind']=='label' for r in row['regions'])
                permitted = part=='train' and row['state']=='ok' and row['key'] in eligible
                self.assertEqual(count,4 if permitted else 0)
                guided += bool(count)
            self.assertEqual(guided,285 if part=='train' else 0)

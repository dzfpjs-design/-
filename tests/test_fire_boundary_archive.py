"""Clock, camera exposure, review separation and recovery. Never read predictions."""
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts import fire_boundary_archive as source, fire_boundary_review as review
from scripts.fire_blind_archive import Clip
from scripts.fire_blind_store import Error, Store
from scripts.fire_blind_infer import digest
from scripts.fire_incident_units import validate_review_records
from tests.test_fire_blind_store import request


class ClockTests(unittest.TestCase):
    def setUp(self):
        self.report = int(datetime(2026,10,10,12,2,59,tzinfo=source.ZONE).timestamp())
        self.camera = 'a-s-mobo-c'
        self.spans = source.parts(self.camera,self.report)
        self.row = dict(view=dict(camera=self.camera,parts=self.spans), reported=self.report)
        self.clips = {}
        for i,p in enumerate(self.spans):
            start = self.report - 179 + (i-1)*10800
            stamps = tuple(start+n*60+21 for n in range(180))
            self.clips[p['stem']] = Clip(Path('none'),digest(i),stamps)

    def test_boundary_selects_original_local_clock_even_after_earlier_missing_minute(self):
        left, right = self.spans
        self.assertEqual((left['start'],right['stop']),(152,32))
        expected = source.select(self.row,self.clips)
        clip = self.clips[left['stem']]
        raw = ''.join(f'{x}.jpg\n' for x in clip.epochs[1:]).encode()
        with self.assertRaises(ValueError):
            source.times(left['stem'],raw)
        clock = source.times(left['stem'],raw,full=False)
        self.clips[left['stem']] = Clip(clip.path,clip.digest,tuple(clock))
        new = source.select(self.row,self.clips)
        self.assertEqual(new['parts'][0]['start'],151)
        self.assertEqual(new['epochs'],expected['epochs'])
        self.assertNotEqual(new['source'],expected['source'])
        self.assertEqual(new['epochs'][30],self.report-38)
        self.assertEqual(new['epochs'][28]-new['epochs'][27],60)

    def test_missing_or_duplicate_target_minute_and_swapped_camera_are_not_repaired(self):
        stem = self.spans[1]['stem']
        clip = self.clips[stem]
        for clocks in (clip.epochs[1:],(clip.epochs[0]-1,)+clip.epochs):
            self.clips[stem] = Clip(clip.path,clip.digest,clocks)
            self.assertIsNone(source.select(self.row,self.clips))
        with self.assertRaises(ValueError):
            source.times(stem,b''.join(f'{t}.jpg\n'.encode() for t in reversed(clip.epochs)))
        self.spans[1]['stem'] = stem.replace('a-s','b-n')
        with self.assertRaises(ValueError):
            source.select(self.row,self.clips)
        for day in ((11,1),(12,21)):
            with self.assertRaises(ValueError):
                source.parts(self.camera, int(datetime(2026,*day,9,tzinfo=source.ZONE).timestamp()))

    def test_windows_merge_only_matching_frame_at_every_common_second(self):
        a = source.select(self.row,self.clips)
        def scene(key):
            return dict(a, uid=key, block='b', camera=self.camera)
        x,y = scene('x'),scene('y')
        joined, = list(review.merge([x,y]))
        self.assertEqual(len(joined['positions']),60)
        self.assertEqual(joined['ids'],['x','y'])
        with self.assertRaises(ValueError):
            list(review.merge([x,dict(y,block='different')]))
        bad = dict(y,parts=[dict(p,stem='wrong') for p in y['parts']])
        with self.assertRaises(ValueError):
            list(review.merge([x,bad]))
        self.assertEqual(len(list(review.merge([x,dict(y,camera='other')]))),2)

    def test_same_calendar_and_shared_third_event_join_transitively(self):
        def group(n, day, keys):
            return dict(irwin=n,day=day,station=n,lat=30.,lon=120.,keys=keys,reported=day*86400)
        prior = {'x':group('x',1,['x','p']), 'y':group('y',20,['y','q'])}
        extra = {'a':group('a',1,['a','r']), 'b':group('b',9,['r','q']),
                 'z':group('z',30,['z'])}
        self.assertEqual(source.grouped(extra,prior),dict(x=1,y=1,a=1,b=1,z=30))

    def test_resume_verifies_status_name_bytes_and_movie_camera(self):
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            stem = self.spans[0]['stem']
            path = source.receipt_for(base,stem)
            txt = base/(stem+'.txt')
            txt.write_bytes(b'timestamps')
            pins = dict(txt=sha256(txt.read_bytes()).hexdigest())
            entry = dict(stem=stem, files=pins, status='complete')
            path.write_text(json.dumps(entry))
            with self.assertRaises(ValueError):
                source.fetch_part(base,stem)
            for suffix in ('wrong','a-s-mobo-c'):
                raw = b'xxxxftyp'+f'HPWREN {suffix} Q4'.encode()
                (base/(stem+'.mp4')).write_bytes(raw)
                pins['mp4'] = sha256(raw).hexdigest()
                path.write_text(json.dumps(entry))
                if suffix == 'wrong':
                    with self.assertRaises(ValueError):
                        source.fetch_part(base,stem)
                else:
                    self.assertEqual(source.fetch_part(base,stem),entry)
            txt.write_bytes(b'lost')
            with self.assertRaises(ValueError):
                source.fetch_part(base,stem)

    def test_cross_file_release_rechecks_every_readers_coverage(self):
        uid, group = 'a'*32,'b'*32
        cases = [dict(id=uid,group=group,times=[0,20,57,73])]
        manifest = dict(cases=cases, seal=digest([review.BINDING,cases]))
        archive = review.BoundaryArchive(manifest,{uid:Clip(Path('none'),'c'*64,(0,20,57,73))})
        with TemporaryDirectory() as tmp:
            store = Store(Path(tmp)/'test.sqlite',manifest)
            for role in ('a','b'):
                for i in range(4):
                    store.delivered(role,uid,i)
                store.save(role,uid,request('smoke'))
            snap = archive.snapshot(store)
            validate_review_records(snap,review.BINDING,(1,1))
            other = snap['cases'][0]['reviews']['b']['answer']
            other['seen'].pop()
            with self.assertRaises(Error):
                validate_review_records(snap,review.BINDING,(1,1))
            del other['followup']
            with self.assertRaises(Error):
                validate_review_records(snap,review.BINDING,(1,1))

    @unittest.skipUnless(os.getenv('GA_FIRE_BOUNDARY_ROOT'), 'Needs raw archive and locked receipts')
    def test_cross_file_pack_is_reproducible_and_unique(self):
        root = Path(os.environ['GA_FIRE_BOUNDARY_ROOT'])
        a = review.load_windows(root, bytes(32))
        b = review.load_windows(root, b'x'*32,verify_bytes=False)
        self.assertTrue(set(a.clips).isdisjoint(b.clips))
        metadata = list(review.windows(root,False))
        unique = {(m['camera'],t) for m,w in metadata for t in w.epochs}
        self.assertEqual(len(unique),3680)
        self.assertEqual(sum(len(w.epochs) for w in a.clips.values()),len(unique))
        self.assertEqual(sum(len(m['ids']) for m,w in metadata),64)
        self.assertEqual(len(a.clips),60)
        self.assertEqual(len({m['block'] for m,_ in metadata}),16)
        self.assertTrue(all(set(c)=={'id','times','group'} for c in a.manifest['cases']))

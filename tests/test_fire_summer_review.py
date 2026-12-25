"""Synthetic receipts and reviewer state only. No historical media or model needed."""
from contextlib import redirect_stdout
from datetime import datetime
from hashlib import sha256
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from threading import Thread
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import fire_boundary_archive as media, fire_summer_registry as registry
from scripts import fire_summer_review as review
from scripts.fire_blind_infer import digest, encode
from tests.test_fire_blind_store import request


class SummerReview(unittest.TestCase):
    def setUp(self):
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.directory = Path(workspace.name).resolve()
        self.root = self.directory/'data'
        self.root.mkdir(mode=0o700)
        self.key = bytes(32)
        self.rows = []
        stamp = int(datetime(2026,8,7,8,58,15,tzinfo=media.ZONE).timestamp())
        for uid,delta in [('one',0),('two',120),('missing',4*3600)]:
            camera = 'Test-n-mobo-c'
            parts = registry.parts(camera,stamp+delta)
            self.rows.append(dict(uid=uid,reported=stamp+delta,view=dict(parts=parts,camera=camera)))
        self.plan = dict(rows=self.rows,registry=registry.REGISTRY,**media.OFFLINE)
        for stem in media.sources(self.plan):
            _,camera,q = re.fullmatch(media.STEM,stem).groups()
            files = {}
            status = 'txt_404' if int(q)>=5 else 'complete'
            if status == 'complete':
                origin = datetime(2026,8,7,3*(int(q)-1),0,15,tzinfo=media.ZONE)
                txt = ''.join(f'{int(origin.timestamp())+i*60}.jpg\n' for i in range(180)).encode()
                video = b'xxxxftyp'+f'HPWREN {camera} Q{q}'.encode()
                for ext,raw in (('txt',txt),('mp4',video)):
                    (self.root/(stem+'.'+ext)).write_bytes(raw)
                    files[ext] = sha256(raw).hexdigest()
            (self.root/(stem+'.json')).write_bytes(encode(dict(stem=stem,status=status,files=files)))
        refs,clips,recovery = media.media_inventory(self.root,self.plan,set())
        windows = [dict(uid=r['uid'],block='private',**registry.select(r,clips)) for r in self.rows[:2]]
        self.raw = dict(media=refs,original_rejections=recovery,windows=windows,
                        omitted={'missing':['txt_404']},**media.OFFLINE)
        self.pin = self.persist()
        self.authorize_fixture()

    def authorize_fixture(self):
        # No production override. Bind the in-memory test process only to
        # these synthetic receipts, before any intentional tampering.
        for module, name, value in ((review.audit,'INVENTORY',self.pin),
                                    (review.intake,'PLAN',digest(self.plan))):
            fixed = patch.object(module,name,value)
            fixed.start()
            self.addCleanup(fixed.stop)

    def persist(self):
        self.raw['plan'] = digest(self.plan)
        (self.root/'plan.json').write_bytes(encode(self.plan))
        (self.root/'inventory.json').write_bytes(encode(self.raw))
        return digest(self.raw)

    def load(self, key=None):
        return review.load_windows(self.root,key or self.key,self.pin)

    def test_clock_mapping_group_and_independent_review_aliases(self):
        first, second = self.load(),self.load(b'k'*32)
        self.assertEqual(first.binding,second.binding)
        self.assertNotEqual(first.manifest['seal'],second.manifest['seal'])
        self.assertTrue(first.clips.keys().isdisjoint(second.clips))
        case, = first.manifest['cases']
        self.assertEqual(set(case),{'id','times','group'})
        self.assertEqual(case['times'],list(range(0,62*60,60)))
        clip = first.clips[case['id']]
        self.assertEqual(clip.frames[31][1],179)
        self.assertEqual(clip.frames[32][1],0)
        self.assertNotIn(b'Test',encode(first.manifest))
        self.assertNotIn(b'private',encode(first.manifest))

    def test_wrong_pin_and_recomputed_window_rejected(self):
        self.pin = 'f'*64
        with self.assertRaises(ValueError):
            self.load()
        self.raw['windows'][0]['epochs'][3] += 3
        self.pin = self.persist()
        self.authorize_fixture()
        with self.assertRaises(ValueError):
            self.load()

    def test_rehashed_group_and_selection_rejected_before_reading_any_recording(self):
        with patch.object(media,'media_inventory',side_effect=AssertionError('premature media read')):
            self.raw['windows'][0]['block'] = self.raw['windows'][1]['block'] = 'override'
            self.pin = self.persist()
            state = self.directory/'desk'
            with self.assertRaisesRegex(ValueError,'Wrong collection inventory'):
                self.cli('init',state)
            self.assertFalse(state.exists())
            with self.assertRaisesRegex(ValueError,'Wrong collection inventory'):
                self.load()
            self.plan['rows'][0]['reported'] += 1
            self.pin = self.persist()
            with patch.object(review.audit,'INVENTORY',self.pin):
                with self.assertRaisesRegex(ValueError,'Wrong selection plan'):
                    self.load()

    def footage(self):
        try:
            import av
            from PIL import Image
        except ModuleNotFoundError:
            self.skipTest('Requires PyAV and Pillow')
        stems = media.sources(self.plan)
        for stem, color in zip(stems[:2], ('red','blue')):
            _,camera,q = re.fullmatch(media.STEM,stem).groups()
            path = self.root/(stem+'.mp4')
            with av.open(str(path),'w') as writer:
                stream = writer.add_stream('mpeg4',rate=1)
                stream.width,stream.height = 32,32
                stream.pix_fmt = 'yuv420p'
                writer.metadata['comment'] = f'HPWREN {camera} Q{q}'
                for _ in range(180):
                    for packet in stream.encode(av.VideoFrame.from_image(Image.new('RGB',(32,32),color))):
                        writer.mux(packet)
                for packet in stream.encode():
                    writer.mux(packet)
            ref = self.raw['media'][stem]
            ref['files']['mp4'] = sha256(path.read_bytes()).hexdigest()
            (self.root/(stem+'.json')).write_bytes(encode(ref))
        _,clips,_ = media.media_inventory(self.root,self.plan,set())
        for row,w in zip(self.rows,self.raw['windows']):
            w.update(registry.select(row,clips))
        self.pin = self.persist()
        self.authorize_fixture()

    def test_cross_file_decoder_and_model_input_use_the_same_real_pixels(self):
        self.footage()
        from PIL import Image
        clip, = self.load().clips.values()
        seq = review.infer.Sequence(clip.digest[:32],clip.epochs,(clip.digest,),video=clip)
        frames = list(seq.frames())
        self.assertEqual(len(frames),62)
        for n,c in ((31,0),(32,2),(0,0),(61,2)):
            raw = clip.verified_frame(n)
            self.assertEqual(frames[n],raw)
            self.assertGreater(Image.open(BytesIO(raw)).getpixel((16,16))[c],240)

    def test_omissions_and_camera_mapping_are_not_trusted(self):
        original = self.raw['windows'].pop()
        self.raw['omitted']['two'] = ['complete']
        self.pin = self.persist()
        self.authorize_fixture()
        with self.assertRaises(ValueError):
            self.load()
        self.raw['omitted'].pop('two')
        self.raw['windows'].append(original)
        self.plan['rows'][0]['view']['parts'][0]['stem'] = '../private'
        self.pin = self.persist()
        self.authorize_fixture()
        with self.assertRaises(ValueError):
            self.load()

    def test_changed_receipt_and_linked_input_rejected(self):
        path = self.root/(media.sources(self.plan)[0]+'.json')
        contents = path.read_bytes()
        path.write_bytes(contents.replace(b'complete',b'clock_rejected'))
        with self.assertRaises(ValueError):
            self.load()
        path.unlink()
        other = self.directory/'other.json'
        other.write_bytes(contents)
        path.symlink_to(other)
        with self.assertRaises(ValueError):
            self.load()

    def test_changed_camera_time_period_rejected(self):
        self.plan['rows'][0]['reported'] = int(datetime(2026,11,3,9,2,tzinfo=media.ZONE).timestamp())
        self.pin = self.persist()
        self.authorize_fixture()
        with self.assertRaises(ValueError):
            self.load()

    def cli(self,action,state,*args):
        argv = ['review',action,'--root',str(self.root),'--inventory-sha256',self.pin,'--state',str(state),
                *(str(value) for value in args)]
        with patch.object(sys,'argv',argv),redirect_stdout(StringIO()):
            review.main()

    def test_reopen_and_restore_with_new_state_and_no_directories_reused(self):
        state, backup = self.directory/'review',self.directory/'backup'
        with self.assertRaises(ValueError):
            self.cli('init',self.root/'within')
        self.cli('init',state)
        with self.assertRaises(FileExistsError):
            self.cli('init',state)
        archive = self.load((state/'mapping').read_bytes())
        store = review.server.reopen(state,archive)
        key, = archive.clips
        for i in range(4):
            store.delivered('a',key,i)
        data = request(submit=False)
        store.save('a',key,data)
        self.cli('backup',state,'--output',backup)
        recovered = review.server.reopen(backup,archive)
        self.assertEqual(store.export(),recovered.export())
        self.assertEqual(recovered.get('a',key)['answer'],data['answer'])
        self.assertNotEqual(review.server.credentials(state),review.server.credentials(backup))
        self.raw['windows'][0]['block'] = self.raw['windows'][1]['block'] = 'different'
        self.pin = self.persist()
        self.authorize_fixture()
        with self.assertRaises(ValueError):
            self.cli('export',state,'--output',self.directory/'result.json')

    @unittest.skipUnless(os.getenv('GA_PLAYWRIGHT_PYTHON'),'Requires Chromium and Playwright')
    def test_browser_draft_restored_after_service_restart(self):
        self.footage()
        state,backup = self.directory/'original',self.directory/'copy'
        self.cli('init',state)
        for active in (state,backup):
            if active==backup:
                self.cli('backup',state,'--output',backup)
            archive = self.load((active/'mapping').read_bytes())
            store = review.server.reopen(active,archive)
            keys = review.server.credentials(active)
            with review.server.ReviewServer(archive,store,keys) as http:
                thread = Thread(target=http.serve_forever,daemon=True)
                thread.start()
                try:
                    process = [os.environ['GA_PLAYWRIGHT_PYTHON'],'-B',str(Path(__file__).with_name('summer_desk.py'))]
                    subprocess.run(process,input=json.dumps(['http://'+http.host,keys['a'],keys['b'],active==backup]),
                                   env={k:v for k,v in os.environ.items() if k!='PYTHONPATH'},
                                   check=True,text=True,timeout=50)
                finally:
                    http.shutdown()
                    thread.join()
            reopened = review.server.reopen(active,archive)
            cid, = archive.clips
            self.assertEqual(reopened.get('a',cid)['answer']['frame'],32)
            self.assertEqual(reopened.get('a',cid)['answer']['note'],'右侧云带')
            self.assertIsNone(reopened.get('b',cid)['answer'])

    def test_checkpoints_bind_input_and_three_arm_recipe_without_predictions(self):
        try:
            from scripts import fire_blind_commit as seal
        except ModuleNotFoundError as exc:
            if exc.name != 'nacl':
                raise
            self.skipTest('Requires PyNaCl')
        archive = self.load()
        folder = self.directory/'sealed'
        folder.mkdir(mode=0o700)
        public = bytes(seal.PrivateKey.generate().public_key)
        seal.publish(folder/'public.key',public)
        seqs = seal.sequences(archive)
        versions = dict(cv2='fixture',numpy='fixture',ort='fixture',pillow='fixture',av='fixture',libav={})
        recipe = dict(arms=list(review.infer.ARMS),weights=review.units.WEIGHTS,thresholds=[.9,.5],
                      sources=review._sources(),versions=versions,provider='cpu')
        plan = review._plan(archive,seqs,public,recipe)
        historical = dict(recipe,sources=review._sources(review.audit.RECEIPT))
        self.assertEqual(historical['sources']['fire_summer_review.py'],review.ORIGINAL_REVIEW)
        self.assertNotIn('fire_summer_audit.py', historical['sources'])
        for receipt in (None, 'f'*64):
            with self.assertRaisesRegex(ValueError,'Changed comparison recipe'):
                review._plan(archive,seqs,public,historical,receipt=receipt)
        review._plan(archive,seqs,public,historical,receipt=review.audit.RECEIPT)
        self.assertNotIn(plan['archive'],(media.PLAN,seal.HOLDOUT))
        run = review.freeze(folder/'plan.json',plan)
        for seq in seqs:
            rows = [dict(epoch=t,**{k:None for k in review.infer.ARMS}) for t in seq.epochs]
            seal.record(folder,seq,run,seal.pack(seq,run,rows,public))
        with patch.object(review,'_runtime',return_value=recipe),redirect_stdout(StringIO()):
            receipt = review.commit(archive,folder,None,1)
        review.verify(self.load(b'r'*32),folder,receipt)
        with self.assertRaises(ValueError):
            review.verify(archive,folder,'e'*64)
        packet = next(folder.glob('*.sealed'))
        packet.write_bytes(packet.read_bytes()[:-1])
        with self.assertRaises(ValueError):
            review.verify(archive,folder,receipt)

    def test_two_people_disagree_then_arbitrate_and_restore(self):
        try:
            from scripts import fire_summer_score as scoring, fire_blind_commit as seal
        except ModuleNotFoundError as exc:
            if exc.name!='nacl':
                raise
            self.skipTest('Requires PyNaCl')
        from tests.test_fire_blind_compare import prediction, LEFT
        state,backup = self.directory/'desk',self.directory/'backup'
        folder,custody,target = self.directory/'packets',self.directory/'custody',self.directory/'scores'
        self.cli('init',state)
        archive = self.load((state/'mapping').read_bytes())
        store = review.server.reopen(state,archive)
        cid, = archive.clips
        seal.prepare(folder,custody)
        public = seal.read(folder/'public.key')
        seq, = seal.sequences(archive)
        recipe = dict(arms=list(review.infer.ARMS),weights=review.units.WEIGHTS,thresholds=[.9,.5],
                      sources=review._sources(),versions=dict.fromkeys('cv2 numpy ort pillow av libav'.split(),'fixture'),
                      provider='cpu')
        run = review.freeze(folder/'plan.json',review._plan(archive,[seq],public,recipe))
        rows = [prediction(t,LEFT if i==2 else None) for i,t in enumerate(seq.epochs)]
        seal.record(folder,seq,run,seal.pack(seq,run,rows,public))
        receipt = review.freeze(folder/'index.json',dict(run=run,packets=seal.checkpoint(folder,[seq],run)))

        def results(path,code=receipt):
            return scoring._compare(self.root,self.pin,path,folder,code,custody,target)

        with self.assertRaisesRegex(ValueError,'Wrong review collection'):
            scoring.score(self.root,self.pin,state,folder,receipt,custody,target)

        smoke = dict(verdict='smoke',boxes=[LEFT],followup=[dict(frame=3,verdict='clear',boxes=[])])
        for actor in ('a','b','judge'):
            with patch.object(scoring.release,'_restore',side_effect=AssertionError('premature access')):
                with self.assertRaisesRegex(ValueError,'Complete every review'):
                    results(state)
            self.assertFalse(target.exists())
            indices = list(range(len(rows))) if actor=='b' else list(range(4))
            for n in indices:
                store.delivered(actor,cid,n)
            store.save(actor,cid,request(seen=indices,**({} if actor=='b' else smoke)))
        self.cli('backup',state,'--output',backup)
        with self.assertRaises(ValueError):
            results(backup,'a'*64)
        self.assertFalse(target.exists())
        self.assertEqual(results(state),results(backup))
        report = json.loads((target/'intervals.json').read_bytes())
        self.assertEqual(report['smoke_views'],1)
        self.assertIsNone(report['independent_fires'])
        self.assertFalse(report['acceptance'] or report['field_evidence'])

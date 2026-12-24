"""Short-lived context across detector batches, tested in the actual vision Python."""
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
import importlib.util
import json
import os
from pathlib import Path
from threading import Lock
from unittest import TestCase, skipUnless

from generic_agents.fire_inference_worker import _score
from scripts.fire_timed_review import sample_times


class Clock(TestCase):
    def test_sample_preserves_source_time(self):
        self.assertEqual(list(sample_times([10,11,12,13,14,15,16],'1/10')),[(0,0.),(3,.3),(6,.6)])
        for bad in ([],[10,9],[1,1],[True]):
            with self.assertRaises(ValueError):
                list(sample_times(bad,'1/10'))

    @skipUnless(os.getenv('GA_FIRE_TEMPORAL'), 'Private paired archive')
    def test_same_frames_and_native_decisions(self):
        from scripts.fire_alert_video import checked
        folder=Path(os.environ['GA_FIRE_TEMPORAL'])
        files=sorted((folder/'跨批复核').glob('*.sha'))
        self.assertEqual(len(files),22)
        for source in files:
            target=folder/'跨批复核二'/source.name
            a,b=[json.loads(checked(p.with_suffix('.json'),p.read_text()))['rows'] for p in (source,target)]
            prior={}
            for left,right in zip(a,b,strict=True):
                self.assertEqual({k:right[k] for k in left if k!='review'},
                                 {k:v for k,v in left.items() if k!='review'})
                result=right.get('review')
                if result:
                    start=prior[result['prior_sha']]
                    self.assertFalse(right['alarm'] or start['alarm'])
                    self.assertEqual(start['visibility'],right['visibility'])
                    self.assertEqual(right['visibility'],'detail')
                    self.assertTrue(1.999999<=right['at']-start['at']<=6.000001)
                    self.assertEqual(int(start['at']//60),int(right['at']//60))
                prior[right['sha']]=right


@skipUnless(importlib.util.find_spec('cv2'), 'Requires the smoke processor runtime')
class Temporal(TestCase):
    def setUp(self):
        import numpy as np
        from generic_agents.smoke_detector import SmokeDetector
        self.bg=np.random.default_rng(11).integers(0,256,(360,640,3),dtype=np.uint8)
        self.detector=SmokeDetector.__new__(SmokeDetector)
        self.detector._lock=Lock()
        self.detector._history=OrderedDict()
        self.detector.primary=lambda _:(.08,None)
        self.detector.secondary=lambda _:(.72,(.2,.1,.3,.2))
        self.context=dict(scope_id='test',source_id='one',view_id='fixed',threshold=.5,
                          _segment=dict(segment='segment1',batch=0))

    def one(self,at,colour):
        import cv2
        photo=self.bg.copy()
        photo[20:40,15:30]=colour
        data=cv2.imencode('.jpg',photo)[1].tobytes()
        segment=self.context['_segment']
        segment['batch']+=1
        t=datetime(2024,1,1,tzinfo=timezone.utc)+timedelta(seconds=at)
        row,=_score(self.detector,[(t,data)],self.context)
        self.assertFalse(self.detector._history)
        segment['history']=json.loads(json.dumps(row.pop('_next_window',{})))
        return row

    def test_distinct_registered_secondary_repeats_only(self):
        self.one(0,0)
        self.assertNotIn('temporal_review',self.one(1,100))
        self.detector.secondary=lambda _:(.61,(.22,.1,.32,.2))
        row=self.one(2,200)
        self.assertEqual(row['temporal_review']['kind'],'secondary')
        self.assertEqual(row['temporal_review']['box'],[.22,.1,.32,.2])
        self.assertFalse(row['alarm'] or row['follow_up'])
        self.assertEqual(row['smoke_probability'],.08)

    def test_context_change_resets(self):
        for key in ('scope_id','source_id','view_id','threshold','segment','batch','gap','duplicate',
                    'backwards','static','pan','poor'):
            with self.subTest(key=key):
                self.setUp()
                self.one(0,0)
                self.one(1,120)
                if key in ('scope_id','source_id','view_id','threshold'):
                    self.context[key]=.6 if key=='threshold' else 'new'
                if key in ('segment','batch'):
                    self.context['_segment'][key]=7 if key=='batch' else 'new'
                if key!='static':
                    self.detector.secondary=lambda _:(.61,(.22,.1,.32,.2))
                if key=='pan':
                    self.bg=self.bg[::-1].copy()
                if key=='poor':
                    self.bg.fill(127)
                result=self.one({'gap':4,'backwards':.5}.get(key,2),0 if key=='duplicate' else 200)
                self.assertNotIn('temporal_review',result)
                self.assertNotIn('comparison_failed',result)

    def test_invalid_history_is_not_an_alarm_failure(self):
        self.one(0,0)
        self.context['_segment']['history']['views'][0][-1]='!'
        self.detector.primary=lambda _:(.91,(.1,.1,.2,.2))
        result=self.one(1,100)
        self.assertTrue(result['alarm'] and result['comparison_failed'])
        self.assertFalse(self.context['_segment']['history'])

    def test_frozen_crosses_batches_and_recovers_without_alarm_suppression(self):
        self.detector.primary=lambda _:(.91,(.1,.1,.2,.2))
        for idx in range(8):
            self.assertNotEqual(self.one(.25*idx,0)['observation_issue'],'frozen')
        stuck=self.one(2,0)
        self.assertEqual(stuck['observation_issue'],'frozen')
        self.assertTrue(stuck['alarm'] and stuck['needs_observation'])
        self.assertNotEqual(self.one(2.25,255)['observation_issue'],'frozen')
        self.assertNotEqual(self.one(5.25,255)['observation_issue'],'frozen')

    @skipUnless(os.getenv('GA_FIRE_TEMPORAL'), 'Private paired archive')
    def test_recheck_each_sample_with_original_pixels_and_archived_scores(self):
        """Exercise current registration, still-image and timing logic without rerunning ONNX."""
        import cv2
        from hashlib import sha256
        from io import BytesIO
        from PIL import Image
        from scripts.fire_alert_video import MANIFEST, checked
        from generic_agents.fire_media_clock import Capture, Timeline
        cv2.setNumThreads(1)
        root=Path(os.environ['GA_FIRE_TEMPORAL'])
        raw=root/'FIRESENSE'
        output=root/'跨批复核二'
        seen=hits=0

        def check(part, samples):
            nonlocal seen,hits
            primary=iter((x['score'],x['box']) for x in samples)
            secondary=iter((x['secondary'],x['secondary_box']) for x in samples)
            self.detector.primary=lambda _:next(primary)
            self.detector.secondary=lambda _:next(secondary)
            window=self.context['_segment']
            window['batch']+=1
            timeline.before(part,window)
            rows=_score(self.detector,part,self.context)
            window['history']=json.loads(json.dumps(rows[-1].pop('_next_window')))
            timeline.after(part,rows,window)
            for row,sample in zip(rows,samples,strict=True):
                seen+=1
                self.assertEqual((row['alarm'],row['follow_up'],row['visibility']),
                                 (sample['alarm'],sample['follow'],sample['visibility']))
                review=row.get('temporal_review')
                if review:
                    self.assertTrue(2000000<=review.pop('media_interval_us')<=6000000)
                    hits+=1
                self.assertEqual(review,sample.get('review'))

        for entry in json.loads(checked(raw/'manifest.json',MANIFEST)):
            key=entry['sha256']
            video=raw/entry['file']
            checked(video,key)
            pts=json.loads(checked(raw/entry['pts_file'],entry['pts_sha256']))
            ref=output/(key+'.json')
            samples=json.loads(checked(ref,ref.with_suffix('.sha').read_text()))['rows']
            times=sample_times(pts,entry['time_base'])
            pos=-1
            reader=cv2.VideoCapture(str(video))
            self.context.update(source_id=key,view_id=key)
            segment=None
            part,group=Capture(),[]
            try:
                for sample,(index,at) in zip(samples,times,strict=True):
                    self.assertEqual((index,at),(sample['frame'],sample['at']))
                    if int(at//60)!=segment:
                        if group:
                            check(part,group)
                        timeline=Timeline()
                        segment=int(at//60)
                        self.context['_segment']=dict(segment=f'{key}-{segment}',batch=0)
                        part,group=Capture(),[]
                    while pos<index:
                        ok,image=reader.read()
                        self.assertTrue(ok)
                        pos+=1
                    photo=Image.fromarray(cv2.cvtColor(image,cv2.COLOR_BGR2RGB))
                    photo.thumbnail((1280,720))
                    buf=BytesIO()
                    photo.save(buf,format='JPEG',quality=72,optimize=False)
                    jpeg=buf.getvalue()
                    self.assertEqual(sha256(jpeg).hexdigest(),sample['sha'])
                    part.append((datetime(2020,1,1,tzinfo=timezone.utc)+timedelta(seconds=at),jpeg))
                    part.media.append((round(at*1000000),index+1))
                    group.append(sample)
                    if len(group)==5:
                        check(part,group)
                        part,group=Capture(),[]
                if group:
                    check(part,group)
            finally:
                reader.release()
        self.assertEqual((seen,hits),(2865,6))


@skipUnless(os.getenv('GA_FIRE_WIRE_ARCHIVE') and os.getenv('GA_SMOKE_PRIMARY_ONNX')
            and importlib.util.find_spec('cv2'), 'Requires local H.264 archive and vision runtime')
class InterruptedView(TestCase):
    def test_unsettled_pan_cannot_be_recertified_by_a_similar_neighbor(self):
        from scripts.fire_alert_video import checked
        from scripts.fire_bench import PRIMARY, SECONDARY, SmokeDetector
        from generic_agents.fire_interval import Review
        from generic_agents.fire_media_clock import Capture
        from generic_agents.fire_visibility import breaks_view

        folder=Path(os.environ['GA_FIRE_WIRE_ARCHIVE'])/'pos11/relay'
        rows=json.loads(checked(folder/'result.json',
            'e798198fc01dc10fdf65d3a30a8b89e0ece720f01b37c34e7c66feb97351beeb'))['rows']
        model=SmokeDetector(os.environ['GA_SMOKE_PRIMARY_ONNX'],os.environ['GA_SMOKE_SECONDARY_ONNX'],
                            primary_sha256=PRIMARY,secondary_sha256=SECONDARY)
        start=datetime(2026,1,1,tzinfo=timezone.utc)
        def sample(i):
            tick=(i-20)*40000
            jpeg=checked(folder/f'{i:06d}.jpg',rows[i]['jpeg'])
            return start+timedelta(microseconds=tick),jpeg,tick,i-19
        window=dict(segment='one',batch=1)
        context=dict(scope_id='test',source_id='fixed',view_id='one',threshold=.5,_segment=window)
        first,second=Capture(),Capture()
        for batch,ids in ((first,[20,27,34,41,48]),(second,[55])):
            for i in ids:
                packet=sample(i)
                batch.append(packet[:2])
                batch.media.append(packet[2:])
        second.interval[36]=[sample(i) for i in (49,52,53,54)]
        ordinary=_score(model,first,context)
        self.assertTrue(breaks_view(ordinary[-1]))
        window.update(batch=2,history=ordinary[-1].pop('_next_window'))
        current=_score(model,second,context)
        check=_score(model,[first[-1],sample(49)[:2]],dict(context,_check_pairs=True))
        self.assertTrue(check[0]['pair_aligned'] and check[1]['alarm'])
        review=Review()
        self.assertIsNone(review.plan(first,ordinary,.5))
        self.assertIsNone(review.plan(second,current,.5))
        self.assertFalse(review.followed)

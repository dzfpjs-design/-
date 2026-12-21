"""Real local inference is opt-in. No camera registration or field evidence here."""
from datetime import timedelta
from importlib.util import find_spec
import os
from pathlib import Path
from threading import Barrier, Lock, current_thread
from unittest import TestCase, skipUnless
from unittest.mock import patch

from generic_agents.fire_inference_worker import _score
from generic_agents.smoke_detector import SmokeDetector
from scripts import fire_watch_timed as watch
from scripts.fire_occurrence_source import verified_json

CONTEXT = dict(scope_id='development',source_id='one',view_id='fixed',threshold=.5)


class Order(TestCase):
    def setUp(self):
        d = self.detector = SmokeDetector.__new__(SmokeDetector)
        d._lock, d._history, d._parallel_cpu = Lock(), {}, True
        self.frames = [(watch.EPOCH+timedelta(seconds=i), bytes([i])) for i in range(5)]
        self.saved = []

        def commit(observed, threshold):
            self.saved.append(observed)
            return dict(observed=observed)

        d._remember = commit
        sizing = patch('generic_agents.smoke_detector._dimensions', return_value=(1920,1080))
        self.dimensions = sizing.start()
        self.addCleanup(sizing.stop)

    def test_overlap_and_capture_order(self):
        barrier = Barrier(5)

        def measure(raw, *args):
            barrier.wait(timeout=5)
            return raw[0]

        self.detector._measure = measure
        rows = _score(self.detector,self.frames,CONTEXT)
        self.assertEqual(self.saved,[0,1,2,3,4])
        self.assertEqual([x['observed'] for x in rows],self.saved)

    def test_failed_group_is_drained_before_next_request(self):
        completed = []

        def measure(raw, *args):
            completed.append(raw[0])
            if raw==b'\1':
                raise ValueError('Invalid camera image')
            return raw[0]

        self.detector._measure = measure
        self.detector._history['previous'] = 1
        with self.assertRaises(ValueError):
            _score(self.detector,self.frames,CONTEXT)
        self.assertFalse(self.saved)
        self.assertFalse(self.detector._history)
        self.detector._measure = lambda raw,*args:raw[0]
        _score(self.detector,self.frames[2:],CONTEXT)
        self.assertEqual(self.saved,[2,3,4])

    def test_large_inputs_and_invalid_usage(self):
        self.dimensions.return_value = (1921,1080)
        main = current_thread()
        self.detector._measure = lambda *_:current_thread() is main
        _score(self.detector,self.frames,CONTEXT)
        self.assertEqual(self.saved,[True]*5)
        with self.assertRaises(ValueError):
            self.detector._ordered_batch(self.frames*2,**CONTEXT)
        self.detector._features = object()
        with self.assertRaises(ValueError):
            self.detector._ordered_batch(self.frames,**CONTEXT)


@skipUnless(os.getenv('GA_WATCH_CLIPS') and find_spec('onnxruntime'), 'Requires sealed local clips and pinned models')
class ModelParity(TestCase):
    def test_same_scores_regions_history_and_alarms(self):
        from generic_agents.fire_compute import load_detector

        root = Path(os.environ['GA_WATCH_CLIPS'])
        clips = verified_json(root/'index.json', watch.ARCHIVE)['clips']
        reference = load_detector('cpu')
        parallel = load_detector('cpu_parallel')
        self.assertIs(parallel._parallel_cpu,True)
        for d in (reference,parallel):
            self.assertEqual((d.primary.digest,d.secondary.digest),watch.rapid.PINS)
        alarms = stale = 0
        for i,(name,start) in enumerate((('project09-label',0),('project09-label',25),
                                        ('project07-label',10),('project00-label',0),
                                        ('project01-unknown',0),('project04-unknown',0),
                                        ('project09-label',25),('project02-label',0))):
            subset = clips[name]['frames'][start:start+5]
            self.assertEqual(len(subset),5)
            batch = [(watch.EPOCH+timedelta(milliseconds=f['t_ms']),watch.photo(root,f['file'],f['sha256']))
                     for f in subset]
            if i==6:
                batch[1],batch[2] = batch[2],batch[1]
            if i==7:
                batch = [(t,batch[0][1]) for t,_ in batch]
            ctx = dict(CONTEXT, _segment=dict(segment=name,batch=0,history={}))
            first = _score(reference,batch,ctx)
            second = _score(parallel,batch,ctx)
            self.assertEqual(first,second)
            self.assertFalse(reference._history or parallel._history)
            self.assertFalse(any(r.get('comparison_failed') or r['secondary_score'] is None for r in second))
            alarms += sum(r['alarm'] for r in first)
            stale += sum(r['observation_issue']=='stale' for r in first)
        self.assertGreater(alarms,0)
        self.assertGreater(stale,0)

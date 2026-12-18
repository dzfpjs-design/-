"""Causal cropping, native geometry and non-interference with primary smoke alerts."""
from importlib.util import find_spec
from pathlib import Path
from unittest import TestCase,skipUnless
import os

READY=all(find_spec(m) for m in ('cv2','PIL','numpy','torch'))
if READY:
    import numpy as np
    import torch
    from scripts import fire_native_result as report
    from scripts import fire_native_compare as evaluation, fire_native_windows as camera
    from scripts import fire_native_fit as fit
    from scripts.fire_onset import read


@skipUnless(READY,'Needs the local image training environment')
class OriginalPixelTest(TestCase):
    def test_no_future_images_or_mixed_views(self):
        rows=[dict(group='a',digest=str(i),stamp=i*60,size=[2048,1536]) for i in range(18)]
        self.assertFalse(camera.prior(rows,12))
        refs=camera.prior(rows,14)
        self.assertEqual([13,11,8,4,0],refs)
        self.assertEqual(refs,camera.prior(rows[:15],14))
        rows[7]['size']=[640,360]
        self.assertEqual(camera.prior(rows,14),[])
        rows[7]['size']=rows[1]['size']
        rows[1]['group']='b'
        self.assertFalse(camera.prior(rows,14))

    def test_search_can_find_change_when_no_detector_responds(self):
        base=np.full((512,768),100,np.uint8)
        active=base.copy()
        active[180:212,264:296]+=75
        quiet=[base]*camera.CHANNELS
        self.assertFalse(camera.proposals(quiet))
        frames=[active]+quiet[1:]
        sites,raw=camera.windows(frames,[])
        self.assertGreater(len(sites),0)
        self.assertTrue(all(s['method']=='motion' for s in sites))
        x,y,w,h=sites[0]['rect']
        self.assertLess(abs((x+.5*w)*768-280),20)
        self.assertLess(abs((y+.5*h)*512-196),20)
        self.assertEqual(len(raw),len(sites)*camera.EDGE**2*camera.CHANNELS)

    def test_flat_image_has_no_registration_and_no_automatic_clear(self):
        image=np.zeros((256,384),np.uint8)
        self.assertIsNone(camera.align([image]*camera.CHANNELS))
        result=evaluation.decision(dict(sequence=None),'sequence',-200)
        self.assertIsNone(result)

    def test_mixed_site_day_does_not_leak(self):
        tags=[dict(event=day,site=site,digest=str(i))
              for i,(day,site) in enumerate([('a','bh'),('a','other'),('b','other'),('c','syp')])]
        self.assertEqual(fit.holdout(tags),{'0':'calibration','1':'exclude','2':'train','3':'calibration'})

    def test_extent_round_trip_preserves_independent_motion(self):
        rect=[.33,.2,.2,.2]
        box=[.4,.27,.46,.33]
        np.testing.assert_allclose(fit.scaled(rect,fit.coordinates(rect,box)),box,atol=1e-6)
        record={'regions':[dict(method='detector',score=.96,rect=rect),
                           dict(method='motion',score=5,rect=rect)]}
        vals=np.zeros((2,5),np.float32)
        self.assertEqual(evaluation.peak(record,vals)['source'],'detector')
        self.assertEqual(evaluation.peak(record,vals,True)['source'],'motion')
        self.assertIsNone(evaluation.decision({'motion':dict(box=box,value=1.)},'motion',1.))

    def test_static_mode_cannot_use_earlier_pixels(self):
        torch.set_num_threads(1)
        inputs=torch.ones((2,6,84,84))*120
        inputs[1,2,:,5:35]+=20
        with torch.inference_mode():
            outputs=fit.Native('static').eval()(inputs)
            torch.testing.assert_close(outputs[0],outputs[1])

    def test_strong_alert_is_retained_and_prior_false_trigger_counts(self):
        region=[.1,.1,.2,.2]
        rows=[dict(group='a',stamp=1,kind='pre_onset',t=-60,truth=[],base=None),
              dict(group='a',stamp=61,kind='annotated',t=0,truth=[region],base=region)]
        summary=report.assess(rows,[],lambda r:[.4,.4,.5,.5])
        self.assertEqual((summary['early'],summary['strict'],summary['prior']),({'a':0},0,1))

    @skipUnless(os.getenv('GA_NATIVE_ROOT'),'Private local archive')
    def test_complete_manifest_and_sealed_scores(self):
        root=Path(os.environ['GA_NATIVE_ROOT'])
        networks=evaluation.models(root)
        self.assertEqual(set(networks),set(fit.METHODS))
        assessment=read(root/camera.HOME/'report.json',
                        'db36802f3c14f0356e29f7722872cca7288b90497563b3d4b357f5ae155aef8d')
        events,days=report.existing.join(root)
        images,limits,regions=report.locked(root)
        self.assertEqual(set(images),{x['key'] for x in events+days})
        for mode,rules in limits.items():
            for name,level in rules.items():
                def get(r):
                    return evaluation.decision(images[r['key']]['scores'],mode,level)
                for prefix,source in [('',get),('combined_',lambda r:r['cue'] or get(r))]:
                    self.assertEqual(report.assess(events,days,source),assessment['items'][prefix+mode+'_'+name])
        self.assertEqual(len(regions),12685)

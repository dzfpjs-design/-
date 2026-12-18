"""Synthetic unit checks and optional verification of the sealed, private camera archive."""
from importlib.util import find_spec
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless

READY=all(find_spec(x) for x in ('onnxruntime','cv2','numpy','PIL'))
if READY:
    import numpy as np
    from scripts import fire_canopy as net, fire_canopy_score as score, fire_canopy_policy as policy
    from scripts import fire_canopy_france as france, fire_canopy_review as review
    from scripts import fire_canopy_extent as extent
    from scripts.fire_onset import read, fingerprint

A=[.2,.2,.25,.25]
B=[.5,.5,.6,.6]


def sample(n,region=A,p=.7,view='A',**kw):
    return dict(dict(stamp=n*60,group=view,digest=view+str(n),size=[640,360],
                     boxes=[[p,region]] if region else []),**kw)


@skipUnless(READY,'Requires the camera ONNX environment')
class CameraReview(TestCase):
    def test_extent_gives_each_day_one_vote(self):
        small=[.4,.4,.6,.6]
        large=[.3,.3,.7,.7]
        rows=[('a',small,large)]*30+[('b',small,small),('c',small,small),('d',A,B)]
        params=extent.fit(rows)
        self.assertEqual(params,dict(days=3,frames=32,scale=[1.,1.]))
        self.assertIsNone(extent.resize(None,[2,2]))
        self.assertEqual(extent.resize([0,0,.5,.5],[2,2]),[0,0,.75,.75])
        with self.assertRaises(ValueError):
            extent.resize(A,[1,float('nan')])

    def test_area_change_can_lose_a_correct_placement_without_changing_prompts(self):
        small=[.4,.4,.6,.6]
        large=[.3,.3,.7,.7]
        results=extent.tally([(small,[small]),(small,[large]),(None,[large])],[2,2])
        self.assertEqual(results,dict(total=3,issued=2,before=1,after=1,lost=1,added=1))
        self.assertEqual(extent.bounds([[2,3],[4,2],[5,6]],[10,10]),[.2,.2,.5,.6])
        with self.assertRaises(ValueError):
            extent.bounds([[1,1],[10,0],[5,6]],[10,10])

    @skipUnless(os.environ.get('GA_CANOPY_ARCHIVE'),'Private sources are not shipped')
    def test_extent_replays_without_changing_original_results(self):
        root=Path(os.environ['GA_CANOPY_ARCHIVE'])
        self.assertEqual(extent.compare(root,'364f91dfe4d3f5eedfd67058c13df41a1029e4f540642d207582e8600471eecc'),
                         'c50ec5d8b2423d0e79c077a1890fa8181cb1be6249f29a3e23235944930c9311')

    def test_one_location_for_overlapping_boxes(self):
        y=np.zeros((1,5,21504),np.float32)
        y[0,:,0]=[508,508,80,80,.52]
        y[0,:,1]=[512,512,80,80,.7]
        y[0,:,2]=[2,2,12,12,.4]
        out=net.choose(y)
        self.assertEqual(len(out),2)
        self.assertEqual(out[0][1],[472/1024,472/1024,552/1024,552/1024])
        self.assertEqual(out[1][1][:2],[0,0])
        y[0,4,-1]=np.nan
        with self.assertRaises(ValueError):
            net.choose(y)

    def test_same_position_background_and_new_smoke(self):
        past=[sample(i) for i in range(9)]
        mark=policy.stream(past)['A8']['rise'][0]
        recent=past[:-2]+[sample(7,B),sample(8,B)]
        new=policy.stream(recent)['A8']['rise'][0]
        self.assertLess(mark,new/5)
        self.assertGreater(new,.7)
        self.assertEqual(policy.stream(recent+[sample(9,B)])['A8'],policy.stream(recent)['A8'])

    def test_no_history_transfer_across_camera_gap_or_resolution(self):
        prior=[sample(i) for i in range(11)]
        for now in (sample(11,B,view='B'),sample(15,B),sample(11,B,size=[800,600])):
            out=policy.stream(prior+[now])[now['digest']]
            self.assertIsNone(out['rise'][1])
            self.assertEqual(out['raw'][1],B)
        for now in (sample(9,B,digest='distinct'),sample(11,B,digest='A0')):
            with self.assertRaises(ValueError):
                policy.stream(prior+[now])

    def test_calibration_uses_earliest_same_day_onset(self):
        frames=[dict(event='day',stamp=t,t=offset,digest=str(t),box=box)
                for t,offset,box in [(10,-500,None),(40,-310,None),(330,0,A),(510,0,B)]]
        self.assertEqual(policy.eligible(frames),{'10','330','510'})
        controls=[dict(raw=[.3,A],rise=[.5,A])]*1441
        cut=policy.threshold(controls)
        self.assertIsNone(policy.decisions(controls[0],cut)['strict'])
        self.assertIsNone(policy.decisions(controls[0],cut)['sparse'])

    def test_original_alarm_wins_over_better_later_annotation(self):
        rows=[dict(key='x',stamp=0,t=0,base=B,truth=[A],group='one',cue=None,kind='annotated'),
              dict(key='y',stamp=60,t=60,base=None,truth=[A],group='one',cue=None,kind='annotated')]
        metrics=score.compare(rows,{'new':{'x':A,'y':A}})['new']
        self.assertEqual(metrics['early'],{'one':60})
        self.assertEqual(metrics['strict'],0)
        self.assertEqual(metrics['alone']['strict'],1)

    def test_bridge_is_not_a_new_episode(self):
        rows=[dict(key=i,stamp=t,part='one',group='one',base=box,cue=None)
              for i,(t,box) in enumerate(((0,A),(300,None),(600,A),(1200,None)))]
        counts=score.burden(rows,{'new':dict.fromkeys(range(4),B)})
        self.assertEqual(counts['base']['episodes'],counts['new']['episodes'])
        self.assertEqual(counts['new']['added'],1)

    def test_unmarked_video_does_not_enter_confirmed_negatives(self):
        row=dict(primary=[.8,A],secondary=[.3,B],base=A,candidates={k:[] for k in net.MODELS})
        stats=france.counts([(row,'hard',[]),(row,'video',None),(row,'matched',[B,A])])['base']
        self.assertEqual((stats['negative'],stats['negative_flag'],stats['located'],stats['unknown_flag']),
                         (1,1,1,1))

    def test_partial_checkpoint_and_changed_manifest_fail(self):
        with TemporaryDirectory() as tmp:
            file=Path(tmp)/'batch.json'
            net.clips.maps.seal(file,dict(plan='v1',rows=[]))
            with self.assertRaises(ValueError):
                net.batch((None,None,None,file,'v1',[sample(1)]))
            with self.assertRaises(ValueError):
                net.batch((None,None,None,file,'v2',[]))
            row=dict(key='A1',ms=1.,boxes=[[.8,A]])
            net.clips.maps.seal(file.with_name('valid.json'),dict(plan='v1',rows=[row]))
            path=file.with_name('valid.json')
            self.assertEqual(net.batch((None,None,None,path,'v1',[sample(1)])),fingerprint(path.read_bytes()))

    @skipUnless(os.environ.get('GA_CANOPY_ARCHIVE'),'Private sources are not shipped')
    def test_frozen_outputs_and_source_clocks(self):
        root=Path(os.environ['GA_CANOPY_ARCHIVE'])
        dest=root/net.HOME
        self.assertEqual(policy.calibrate(root),read(dest/'calibration.json',score.CALIBRATION))
        events,days=score.archive.join(root)
        stacked={}
        for title,rows,fn,pin in [
            ('fires',events,score.compare,'fc332acc3eecc4be7a326da3936254f06a0390d5a0584b30637814692cd2abf1'),
            ('background-quokka-raccoon',days,score.burden,'432f689fe37338b910d0178ff99704d5d5a9c429e226bd048d9ca2530fc82539')]:
            record=read(dest/(title+'.json'),pin)
            inputs={k:{p:v[p] for p in (net.EVENTS if rows is events else net.CONTROL)}
                    for k,v in record['inputs'].items()}
            out,_=score.signals_for(root,rows,inputs,score.settings(root))
            self.assertEqual(fn(rows,out),record['result'])
            # Additional sensitivity check with both original review locations
            # retained ahead of any new detector.
            extra={mode:{r['key']:r['cue'] or out[mode][r['key']] for r in rows}
                   for mode in ('raccoon_strict','raccoon_fixed','quokka_fixed')}
            stacked[title]=dict(pin=pin,results=fn(rows,extra))
        self.assertEqual(stacked,read(dest/'supplement.json',
                         'afa5a5da9aec96d292ddcb82a26a5cd3ef5706dcab38724b60edab6fb8774c7b'))
        folder=root/review.trial.HOME
        data=review.compare(folder)
        self.assertEqual(sum(len(v['images']) for v in data.values()),49)
        self.assertEqual([v['clock'] for v in data['crystal']['images'] if v['frame']==26],['13:39:26.83'])
        result=read(dest/france.photos.FOLDER/'result.json',
                    'e18ea0645d1e3c84c800e98cdf29dce32cef48bb7ceb40e664fa7c8c8aeef302')
        self.assertEqual(result['source'],'d9e8a1555cc73fe37cdd5f610f4c0d23e3fa686c5e1b17696bea2439230d60a7')
        self.assertEqual(len(list(france.references(root))),1230)
        self.assertEqual(france.compare(root,result['source']),
                         'e18ea0645d1e3c84c800e98cdf29dce32cef48bb7ceb40e664fa7c8c8aeef302')

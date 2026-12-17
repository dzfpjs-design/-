"""Archive joins and model evaluation cannot promote camera dates to confirmed fires."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch
import json
import os
import shutil

from scripts.fire_state_archive import incident_id, shapes, store, verify
from scripts.fire_state_link import point_check, partition, clock_check, score, run
from scripts.fire_single_crop import accepted, project, propose, window
from scripts.fire_state_review import summary, read_archive


class Archives(TestCase):
    def test_snapshot_edit_and_partial_response_rejected(self):
        with TemporaryDirectory() as tmp:
            target=Path(tmp)/'sample'
            store(target,b'old')
            store(target,b'old')
            with self.assertRaises(ValueError):
                store(target,b'edited')
            with self.assertRaises(ValueError):
                verify(b'{}','0'*64)
        p={'OBJECTID':1}
        item=dict(attributes=p,geometry=dict(rings=[[[-118,33],[-119,33],[-118,34],[-118,33]]]))
        packet=dict(features=[item],geometryType='esriGeometryPolygon',spatialReference=dict(wkid=4326))
        self.assertEqual(set(shapes(packet,[1],{1:p})),{1})
        for changes in (dict(exceededTransferLimit=True),dict(features=[]),dict(features=[item,item]),
                        dict(spatialReference=dict(wkid=3857))):
            with self.assertRaises(ValueError):
                shapes({**packet,**changes},[1],{1:p})
        with self.assertRaises(ValueError):
            shapes(packet,[1],{1:{'OBJECTID':1,'FIRE_NAME':'other'}})
        self.assertIsNone(incident_id('00000000-0000-0000-0000-000000000000'))
        self.assertIsNone(incident_id('NOT REPORTED'))

    def test_holes_islands_and_boundary(self):
        def square(k):
            return [(k,k),(k,-k),(-k,-k),(-k,k),(k,k)]
        rings=[square(3),square(2),list(reversed(square(1)))]
        self.assertTrue(point_check(rings,(0.,0.))['inside'])
        self.assertFalse(point_check(rings,(0.,1.5))['inside'])
        self.assertTrue(point_check(rings,(0.,2.5))['inside'])
        self.assertFalse(point_check(rings,(4.,0.))['inside'])
        self.assertTrue(point_check(rings,(0.,3.))['boundary'])
        self.assertFalse(point_check(rings,(0.,3.))['inside'])

    def test_duplicate_irwin_and_ambiguous_agency_excluded(self):
        pair=dict(irwin='unique',inside=True,boundary=False,initial=True,map_check=dict(inside=True))
        base=dict(pair=pair,issues=[],ambiguous=False,other=0,eligible=True,clock_ok=True,fire='test')
        self.assertTrue(partition([deepcopy(base)])[0]['strict'])
        same=partition([deepcopy(base),deepcopy(base)])
        self.assertFalse(any(r['inside_match'] for r in same))
        for change in (dict(other=1),dict(eligible=False),dict(clock_ok=False),dict(ambiguous=True),
                       dict(pair={**pair,'initial':False}),dict(pair={**pair,'map_check':dict(inside=False)})):
            self.assertFalse(partition([{**deepcopy(base),**change}])[0]['strict'])

    def test_different_camera_and_wrong_year_not_credited(self):
        frame=dict(file='photo',timestamp=101,sha256='sha',onset=100,group='west',t=1,
                   url='https://cdn.hpwren.ucsd.edu/archive')
        view=dict(group='west',onset=100)
        c=dict(file='photo',stamp=101,sha256='sha',onset=100,source=frame['url'],
               epoch=101,t=1,camera_t=1,status='exact_second')
        self.assertTrue(clock_check(c,frame,view))
        self.assertFalse(clock_check({**c,'status':'wrong_year'},frame,view))
        self.assertFalse(clock_check({**c,'epoch':160,'camera_t':60},frame,view))
        with self.assertRaises(ValueError):
            clock_check(c,frame,{**view,'group':'east'})

    def test_no_prior_credit_or_retiming(self):
        rows=[dict(group=str(i),prior={'test':prior},seconds={'test':t})
              for i,(prior,t) in enumerate([(True,0),(False,59),(False,60),(False,601),(False,None)])]
        v=score({r['group'] for r in rows},{'all':dict(details=rows,responses={'test':[]})})
        self.assertEqual(v['methods']['test'],dict(before=1,first_under_60=1,first_at_60=1,within_600=2))
        timeline=[[dict(alarm=True,t=-1,extra=None),dict(alarm=True,t=0,extra=None)],
                  [dict(alarm=False,t=60,extra=dict(confirmed=True,cost_ms=5))]]
        stats=summary(timeline)
        self.assertEqual(stats['baseline']['first_under_60'],0)
        self.assertEqual(stats['combined']['before'],1)
        self.assertEqual(stats['combined']['first_at_60'],1)


class Recheck(TestCase):
    def test_original_actions_unchanged_and_max_one_box(self):
        proposal=dict(primary_or_review=False,box=[.2,.3,.4,.4],second_box=[.7,.7,.8,.8],
                      yolo11n=.2,yolov8s=.8)
        self.assertEqual(propose(proposal),tuple(proposal['box']))
        self.assertIsNone(propose({**proposal,'primary_or_review':True}))
        self.assertEqual(propose({**proposal,'box':[0,0,.8,.6]}),tuple(proposal['second_box']))
        self.assertIsNone(propose({**proposal,'yolo11n':.19,'yolov8s':.49}))

    def test_crop_is_clamped_at_pixel_edges(self):
        region=window([.9,.92,.99,.95],641,301)
        self.assertEqual(region,(320,150,321,151))
        match=project((641,301),region,(0,0,1,1))
        self.assertEqual(match,[320/641,150/301,1.,1.])
        self.assertTrue(accepted(match,dict(score=.5,box=match)))
        self.assertFalse(accepted(match,dict(score=.499,box=match)))
        self.assertFalse(accepted(match,dict(score=.99,box=[0,0,.1,.1])))
        self.assertFalse(accepted(match,dict(score=.99,box=None)))


@skipUnless(os.getenv('GA_FIRE_RESEARCH'),'Needs the private camera and incident snapshots')
class PairedReplay(TestCase):
    def test_frozen_crop_recovery_refuses_a_changed_checkpoint(self):
        from scripts.fire_single_crop import run as replay

        original = Path(os.environ['GA_FIRE_RESEARCH']).resolve()
        with TemporaryDirectory() as tmp, patch('scripts.fire_single_crop.ProcessPoolExecutor') as pool:
            root = Path(tmp)
            for name in ('样本库', '盲测'):
                (root / name).symlink_to(original / name, target_is_directory=True)
            batches = Path('事故核对/单次放大')
            folder = shutil.copytree(original / batches, root / batches)
            result = folder / 'results.json'
            frozen = result.read_bytes()
            result.unlink()
            replay(root, 1)
            self.assertEqual(result.read_bytes(), frozen)
            chunk = folder / '0000.json'
            archived = chunk.read_bytes()
            data = json.loads(archived)
            data['payload']['items'][0]['score'] = -1
            chunk.write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, 'damaged crop checkpoint'):
                replay(root, 1)
            self.assertEqual(result.read_bytes(), frozen)
            chunk.write_bytes(archived)
            replay(root, 1)
            self.assertEqual(result.read_bytes(), frozen)
            pool.return_value.__enter__.return_value.map.assert_not_called()

    def test_pinned_join_and_originals(self):
        root=Path(os.environ['GA_FIRE_RESEARCH'])
        report,scores=run(root)
        self.assertEqual(sum(report['years'].values()),4266)
        self.assertEqual(report['polygons'],49)
        self.assertEqual([scores['cohorts'][k]['groups'] for k in ('pair','inside_match','strict')],[18,5,2])
        pairs=[r['pair'] for r in report['rows'] if r['pair']]
        self.assertEqual(len(set(p['irwin'] for p in pairs)),18)
        self.assertEqual({r['fire'] for r in report['rows'] if r['strict']},
                         {'20240622_Border58Fire','20240825_TenajaFire'})
        self.assertFalse(any(r['strict'] for r in report['rows'] if r['clock_status']=='wrong_year'))

    def test_local_training_exclusion_and_corrections(self):
        overview,rows=read_archive(Path(os.environ['GA_FIRE_RESEARCH']))
        self.assertEqual(len(rows),107)
        self.assertEqual((overview['raw']['frames'],overview['raw']['calls']),(734,132))
        self.assertEqual((overview['corrected']['frames'],overview['corrected']['calls']),(727,130))
        self.assertEqual((overview['isolated']['frames'],overview['isolated']['calls']),(643,105))
        self.assertEqual(overview['isolated']['combined']['first_under_60'],3)
        self.assertEqual(overview['isolated']['baseline']['first_under_60'],1)
        self.assertEqual(overview['screened']['new_frames'],1)

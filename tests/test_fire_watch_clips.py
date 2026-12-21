"""Clock isolation, label ambiguity and input integrity for offline intervals."""
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
import json

from scripts import fire_watch_clips as clips


def rows(times, poses=None):
    epoch = datetime(2015,1,1)
    return [[i, None if ms is None else
             [(epoch+timedelta(milliseconds=ms)).isoformat(timespec='milliseconds'),
              poses[i] if poses else '1/2/3'],None] for i,ms in enumerate(times)]


def box(x=.25,y=.6):
    return [dict(box=[x,.2,x+.1,y],keyframe=True)]


class Windows(TestCase):
    def test_guard_on_both_sides_of_old_region_and_thumbnail(self):
        frames=rows(range(0,500000,1000))
        for i in range(80,241):
            frames[i][2]='already-opened'
        labels={i:box() for i in range(500)}
        windows,reasons=clips.choose(frames,160,380,4,labels)
        self.assertEqual(165+4+9,reasons['previous'])
        self.assertEqual(windows['label']['indices'],list(range(4,64)))
        self.assertEqual(windows['unknown']['indices'],[])
        self.assertEqual(windows['label']['runs'],3)

    def test_invalid_clock_repeated_clock_pose_and_time_breaks(self):
        frames=rows([0,1200,1200,None,4100,5600,6900,13000,15000,16500,16000,17000],
                    ['a']*6+['b']*6)
        windows,reasons=clips.choose(frames,500,500,0,{})
        self.assertEqual(reasons,dict(clock_repeat=2,unreadable=1,pose_change=1,clock_gap=2))
        self.assertEqual(windows['unknown']['indices'],[7,8,9])
        self.assertEqual(windows['unknown']['shortfall'],57)
        self.assertEqual(windows['label']['shortfall'],60)

    def test_best_cadence_for_equal_coverage_does_not_invent_frames(self):
        frames=rows([2700*i for i in range(3)]+[8000+i*1600 for i in range(60)])
        windows,_=clips.choose(frames,500,500,0,{})
        self.assertEqual(windows['unknown']['indices'],list(range(3,63)))

    def test_ambiguous_label_boundary_is_not_unknown_or_positive(self):
        frames=rows(range(0,12000,1000))
        labels={i:box() for i in range(4,8)}
        windows,reasons=clips.choose(frames,500,500,2,labels)
        self.assertEqual(reasons['outside'],4)
        self.assertEqual(reasons['mixed'],4)
        self.assertEqual(windows['unknown']['indices'],[2,3])
        self.assertEqual(windows['label']['indices'],[6,7])

    def test_native_frame_minus_offset_and_reset_threshold(self):
        frames=rows([0,1000,1500,3500,5510])
        labels={i:box(.1*i) for i in range(5)}
        item=dict(name='project00',frames=frames,labels=labels,delta=2)
        sequence=clips.part(item,'label',dict(indices=[2,3,4], shortfall=57),{2:{},3:{},4:{}})
        a,b,c=sequence['frames']
        self.assertEqual([a['t_ms'],b['t_ms'],c['t_ms']],[0,2000,4010])
        self.assertEqual([a['reset'],b['reset'],c['reset']],[True,False,True])
        self.assertEqual(a['labels'],[labels[2],labels[1],labels[0]])
        self.assertEqual(c['labels'],[labels[4],labels[3],labels[2]])
        self.assertIsNone(clips.part(item,'label',dict(indices=[]),{}))

    def test_reject_masked_target_wrong_kind_and_position_change(self):
        frames=rows([0,1300])
        item=dict(name='project00',frames=frames,labels={0:box(),1:box(y=.99)},delta=0)
        window=dict(indices=[0,1])
        with self.assertRaises(ValueError):
            clips.part(item,'label',window,{0:{},1:{}})
        item['labels'][1]=box()
        with self.assertRaises(ValueError):
            clips.part(item,'unknown',window,{0:{},1:{}})
        frames[1][1][1]='1/2/4'
        with self.assertRaises(ValueError):
            clips.part(item,'label',window,{0:{},1:{}})

    def test_verify_rejects_changed_image_prior_reuse_or_changed_clock(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            name='project00'
            item=dict(name=name,frames=rows([0,2000,4000]),labels={},delta=0)
            selection=dict(unknown=dict(indices=[1,2],shortfall=58))
            receipts={}
            for i in (1,2):
                path=root/(name+'-'+str(i)+'.jpg')
                path.write_bytes(bytes([i]))
                receipts[i]=dict(file=path.name,sha256=sha256(path.read_bytes()).hexdigest())
            record=clips.part(item,'unknown',selection['unknown'],receipts)
            data=dict(plan='pin',clips={name+'-unknown':record},**clips.OFFLINE)
            fn=root/'index.json'
            fn.write_text(json.dumps(data))
            plan=dict(clips={name:dict(selected=selection)})
            def verify():
                clips.verify([item],root,plan,'pin',sha256(fn.read_bytes()).hexdigest())
            verify()
            item['frames'][0][2]=receipts[2]['sha256']
            with self.assertRaises(ValueError):
                verify()
            item['frames'][0][2]=None
            item['frames'][2][1][0]='2015-01-01T00:00:04.010'
            with self.assertRaises(ValueError):
                verify()
            item['frames']=rows([0,2000,4000])
            path.write_bytes(b'changed')
            with self.assertRaises(ValueError):
                verify()

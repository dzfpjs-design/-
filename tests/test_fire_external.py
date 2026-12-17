"""Offline PyroNear import contract. No network or model dependencies."""
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from scripts.fire_external import annotation, choose, history, propagation
from scripts.fire_external_fetch import Segment, SIZE


class ExternalReplayTest(TestCase):
    def test_boxes_allow_multiple_and_unknown_not_a_negative(self):
        self.assertEqual(annotation(''),[])
        self.assertEqual(annotation('1 .5 .5 .2 .4\n1 .3 .7 .2 .1')[0], [.4,.3,.6,.7])
        for bad in ['0 .3 .2 .1 .1','1 NaN .3 .2 .2','1 .2 .5 -.01 .3',
                    '1 .8 .5 .9 .2','1 .2 .1']:
            with self.assertRaises(ValueError):
                annotation(bad)

    def test_only_older_references_per_window(self):
        stamp=datetime(2024,1,1,10,0)
        slots=[(stamp-timedelta(seconds=t), str(t), []) for t in (-300,255,645,855)]
        self.assertEqual([s[1] for s in history(stamp,slots)],['255','645','855'])
        self.assertIsNone(history(stamp,slots[1:3]))
        self.assertIsNone(history(stamp,[slots[0]]+slots[2:]))

    def test_civil_date_not_reused(self):
        rows=[dict(day='2024-01-'+day,site=station,view=station+'-1',rank=[0,False,0,day])
              for day,station in [('01','a'),('01','b'),('02','b'),('03','a'),('04','b')]]
        selected=choose(rows,3)
        self.assertEqual([s['day'][-2:] for s in selected[:2]],['01','04'])
        self.assertEqual(len(set(s['day'] for s in selected)),3)

    def test_duplicate_labels_not_called_interpolated(self):
        with TemporaryDirectory() as folder:
            root=Path(folder)
            (root/'labels').mkdir()
            for minute in ('04','05','06'):
                stem='sdis-07_brison-125_2024-01-01T11-'+minute+'-00'
                (root/'labels'/(stem+'.txt')).write_text('1 .5 .5 .2 .2')
            flags,summary=propagation(root)
            self.assertEqual(len(flags),2)
            self.assertEqual(summary['exact_pairs'],2)
            self.assertEqual(summary['linear_triplets'],0)

    def test_sparse_segment_cannot_read_outside_requested_bytes(self):
        z=Segment(SIZE-8,b'abcdefgh')
        self.assertEqual(z.seek(-4,2),SIZE-4)
        self.assertEqual(z.read(),b'efgh')
        z.seek(0)
        with self.assertRaises(ValueError):
            z.read(2)

"""Local-only checks for the additional FIgLib clip selection and source alignment."""
from datetime import datetime, timezone
from importlib.util import find_spec
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

AVAILABLE=bool(find_spec('PIL') and find_spec('numpy'))
if AVAILABLE:
    from PIL import Image
    from scripts.fire_fresh import reconcile, truth, yolo
    from scripts.fire_fresh_source import LABEL, clock, freeze
    from scripts.fire_fresh_original import Budget, compare


@unittest.skipUnless(AVAILABLE,'Smoke replay dependencies required')
class ArchiveTests(unittest.TestCase):
    def test_release_summer_and_winter_times(self):
        for month,hour in ((7,14),(1,13)):
            stamp=f'2020_{month:02}_13T{hour:02}_02_00'
            m=LABEL.fullmatch('hpwren_figlib_siteX01000_'+stamp)
            expected=datetime(2020,month,13,12,2,tzinfo=timezone.utc)
            self.assertEqual(clock(m),expected.timestamp())

    def test_omitted_frames_are_not_controls(self):
        boxes=yolo('0 0.5 0.5 0.2 0.4')
        self.assertEqual(boxes,[[.4,.3,.6,.7]])
        for t,regions,state in ((-60,[],'pre_onset'),(-1,[],'omitted'),(-30,boxes,'omitted'),
                                (0,[],'missing_annotation'),(60,boxes,'annotated'),
                                (61,boxes+boxes,'multiple')):
            row=truth('abc','day',t,regions)
            self.assertEqual(row['box_status'],state)
            self.assertEqual(row['box'] is not None,state=='annotated')
        for text in ('0 nan .5 .4 .4','1 .5 .5 .2 .2','0 0 .5 .3 .4','0 .2 .4 0 .5'):
            with self.assertRaises(ValueError):
                yolo(text)

    def test_timestamp_link_is_exact_even_with_missing_zero(self):
        seq={-1:dict(stamp=59),59:dict(stamp=119)}
        images=[dict(stamp=59),dict(stamp=119)]
        self.assertEqual(set(reconcile(seq,images,{'119':'value'})),{59,119})
        for frames,labels in ((images[1:],{}),(images+images,{}),(images,{'120':'value'})):
            with self.assertRaises(ValueError):
                reconcile(seq,frames,labels)
        with self.assertRaises(ValueError):
            reconcile({-1:dict(stamp=59),61:dict(stamp=119)},images,{})

    def test_different_images_and_geometry(self):
        def jpeg(size,level):
            buf=BytesIO()
            Image.new('RGB',size,(level,level,level)).save(buf,'JPEG')
            return buf.getvalue()
        frame=jpeg((400,300),10)
        self.assertEqual(compare(frame,jpeg((320,240),10)),([400,300],0.))
        self.assertGreater(compare(frame,jpeg((320,240),150))[1],4.)
        with self.assertRaises(ValueError):
            compare(frame,jpeg((320,160),10))

    def test_persisted_budget_and_freeze(self):
        with TemporaryDirectory() as folder:
            root=Path(folder)
            freeze(root/'budget.json',1_479_999_990)
            Budget(root).reserve(9)
            with self.assertRaises(ValueError):
                Budget(root).reserve(2)
            with self.assertRaises(ValueError):
                freeze(root/'budget.json',0)
            self.assertEqual(json.loads((root/'raw-budget.json').read_bytes()),9)

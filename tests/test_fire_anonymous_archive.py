"""Private archive invariants. Synthetic photographs, no application, model or database."""
from hashlib import sha256
from importlib.util import find_spec
from io import BytesIO
import json
import os
from pathlib import Path
import tarfile
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

READY = all(find_spec(n) for n in ('cv2','numpy','PIL','defusedxml'))
if READY:
    from defusedxml.common import DTDForbidden
    from PIL import Image
    from scripts import fire_anonymous_archive as archive


def jpeg(color, size=(640,480)):
    buffer = BytesIO()
    Image.new('RGB',size,color).save(buffer,'JPEG')
    return buffer.getvalue()


def xml(stem, xmin='0.0'):
    return (f'<annotation><filename>{stem}.jpeg</filename>'
            '<size><width>640</width><height>480</height></size>'
            f'<object><name>smoke</name><bndbox><xmin>{xmin}</xmin><ymin>120</ymin>'
            '<xmax>640</xmax><ymax>480</ymax></bndbox></object></annotation>').encode()


def pack(source, edition, members):
    path = source/f'AIM-{edition}.tar.gz'
    with tarfile.open(path,'w:gz') as output:
        for name,data in members:
            header = tarfile.TarInfo(name)
            header.size = len(data)
            output.addfile(header, BytesIO(data))
    return sha256(path.read_bytes()).hexdigest()


@skipUnless(READY,'Requires the offline image runtime')
class AnonymousArchive(TestCase):
    def test_archive_pairing_excludes_both_conflicting_copies(self):
        black,white,red = jpeg('black'),jpeg('white'),jpeg('red')
        # Add a JPEG comment. Different bytes still represent identical decoded pixels.
        annotated = black[:2]+b'\xff\xfe\x00\x04xx'+black[2:]
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root/'首分钟补标'
            src.mkdir()
            one = pack(src,'1.0',[('a.jpeg',black),('a.xml',xml('a')),('b.xml',xml('b')),
                                  ('b.jpeg',white),('._a.jpeg',b'ignored')])
            two = pack(src,'2.0',[('c.xml',xml('c','10')),('c.jpeg',annotated),
                                  ('d.jpeg',white),('d.xml',xml('d')),('e.xml',xml('e')),
                                  ('e.jpeg',red)])
            pins = {'AIM-1.0.tar.gz':one,'AIM-2.0.tar.gz':two}
            with patch.object(archive,'AIM',pins),patch.object(archive,'COUNT',{'1.0':2,'2.0':3}):
                result = archive.build(root)
                self.assertEqual((result['accepted'],result['cross_edition'],result['conflicts']),(2,2,1))
                dest = root/archive.HOME
                inputs = json.loads((dest/'inputs.json').read_bytes())['rows']
                labels = json.loads((dest/'labels.json').read_bytes())['rows']
                self.assertEqual([r['key'] for r in inputs],[sha256(x).hexdigest() for x in (white,red)])
                self.assertEqual([r['key'] for r in inputs],[r['key'] for r in labels])
                self.assertEqual(labels[0]['truth'],[[0,.25,1,1]])
                self.assertEqual(set(inputs[0]),{'file','key','edition','size'})
                self.assertEqual(len(list((dest/'images').iterdir())),2)
                self.assertEqual((dest/inputs[0]['file']).read_bytes(),white)
                audit = json.loads((dest/'report.json').read_bytes())
                self.assertEqual(len(audit['duplicates'][audit['conflicts'][0]]),2)
                self.assertEqual(archive.build(root),result)
                (dest/'labels.json').write_bytes(b'changed')
                with self.assertRaisesRegex(ValueError,'Frozen archive differs'):
                    archive.build(root)
                self.assertEqual((dest/'labels.json').read_bytes(),b'changed')

    def test_invalid_pair_or_archive_is_never_published(self):
        picture = jpeg('white')
        for pairs, reason in [
            ([('a.jpeg',picture)], 'Unpaired'),
            ([('a.jpeg',picture),('a.jpeg',picture)], 'Repeated JPEG'),
            ([('../a.jpeg',picture)], 'Invalid archive member'),
            ([('a.xml',xml('b'))], 'Wrong annotation pairing'),
            ([('a.jpeg',jpeg('white',(48,48)))], 'Unexpected image layout'),
            ([('a.jpeg',picture[:-8])], 'Incomplete JPEG'),
            ([('a.xml',xml('a'))], 'Archive changed'),
        ]:
            with self.subTest(reason=reason),TemporaryDirectory() as tmp:
                root = Path(tmp)
                src = root/'首分钟补标'
                src.mkdir()
                pin = pack(src,'1.0',pairs)
                if reason=='Archive changed':
                    pin = '0'*64
                with patch.object(archive,'AIM',{'AIM-1.0.tar.gz':pin}):
                    with self.assertRaisesRegex(ValueError,reason):
                        archive.build(root)
                self.assertEqual(list(root.iterdir()),[src])

    def test_invalid_labels_never_get_clamped_or_reclassified(self):
        for value in ('nan','inf','-1','640'):
            with self.subTest(x=value), self.assertRaisesRegex(ValueError,'Invalid smoke'):
                archive.annotation(xml('sample',value),'sample')
        with self.assertRaisesRegex(ValueError,'Wrong class'):
            archive.annotation(xml('a').replace(b'smoke',b'unknown'),'a')
        with self.assertRaises(DTDForbidden):
            archive.annotation(b'<!DOCTYPE annotation>'+xml('a'),'a')

    @skipUnless(os.getenv('GA_FIRE_AIM_ROOT'),'Requires private AIM archive')
    def test_private_archive_frozen_rows(self):
        root = Path(os.environ['GA_FIRE_AIM_ROOT'])/archive.HOME
        inputs,labels = (root/'inputs.json').read_bytes(),(root/'labels.json').read_bytes()
        self.assertEqual(sha256(inputs).hexdigest(),'9f6a1b3bd42012a0a245960020248725b6b51ed6f1b0d2098b41676c28db7eae')
        self.assertEqual(sha256(labels).hexdigest(),'8738b1cb9a08fbbd7bb6e66f20a16cf9fcd1c8b97a81364da28fe8de24117fab')
        rows = json.loads(inputs)['rows']
        truth = json.loads(labels)['rows']
        report = json.loads((root/'report.json').read_bytes())
        self.assertEqual(len(rows),2919)
        self.assertEqual(sum(len(v['truth']) for v in truth),3045)
        self.assertEqual((len(report['conflicts']),report['cross_edition']),(8,[]))
        excluded = {r['key'] for key in report['conflicts'] for r in report['duplicates'][key]}
        for row,tag in zip(rows,truth,strict=True):
            self.assertEqual(row['key'],tag['key'])
            self.assertNotIn(row['key'],excluded)
            self.assertEqual(sha256((root/row['file']).read_bytes()).hexdigest(),row['key'])

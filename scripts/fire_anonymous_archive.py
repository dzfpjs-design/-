"""Build a private static AIM localization archive. No camera, time or incident inference."""
import argparse
from collections import defaultdict
import hashlib
import io
import json
import os
from pathlib import Path
import re
import tarfile
from tempfile import TemporaryDirectory

from defusedxml.ElementTree import fromstring
from PIL import Image

from scripts.fire_first_truth_audit import AIM
from scripts.fire_onset import fingerprint, require, serialize


HOME = '匿名烟框-1218'
SIZE = (640, 480)
COUNT = {'1.0': 744, '2.0': 2191}


def annotation(raw, stem):
    root = fromstring(raw, forbid_dtd=True)
    require(root.tag == 'annotation' and root.findtext('filename') == stem+'.jpeg',
            'Wrong annotation pairing')
    size = tuple(int(root.findtext('size/'+d)) for d in ('width','height'))
    require(size == SIZE, 'Unexpected annotation dimensions')
    w,h = size
    boxes = []
    for item in root.findall('object'):
        require(item.findtext('name') == 'smoke' and len(item.findall('bndbox')) == 1,
                'Wrong class or rectangle count')
        x,y,u,v = (float(item.findtext('bndbox/'+d)) for d in ('xmin','ymin','xmax','ymax'))
        require(0 <= x < u <= w and 0 <= y < v <= h, 'Invalid smoke rectangle')
        boxes.append((x/w,y/h,u/w,v/h))
    require(boxes and len(boxes)==len(set(boxes)), 'Missing or repeated smoke rectangle')
    return tuple(sorted(boxes))


def photo(raw, folder):
    require(raw.endswith(b'\xff\xd9'), 'Incomplete JPEG')
    with Image.open(io.BytesIO(raw), formats=['JPEG']) as im:
        require(im.mode == 'RGB' and im.size == SIZE and im.getexif().get(274,1)==1,
                'Unexpected image layout')
        pixels = fingerprint(im.tobytes())
    key = fingerprint(raw)
    dest = folder/(key+'.jpg')
    if not dest.exists():
        with dest.open('xb') as f:
            f.write(raw)
    require(fingerprint(dest.read_bytes()) == key, 'Stored JPEG changed')
    return key,pixels


def pairs(source, edition, folder):
    """Verify and consume the same descriptor. Never extract paths supplied by the tar."""
    name = 'AIM-'+edition+'.tar.gz'
    photos, labels = {}, {}
    path = source/name
    require(not path.is_symlink() and path.is_file(), 'Missing source archive')
    with path.open('rb') as stream:
        require(hashlib.file_digest(stream,'sha256').hexdigest()==AIM[name], 'Archive changed')
        stream.seek(0)
        with tarfile.open(fileobj=stream, mode='r|gz') as archive:
            for member in archive:
                part = Path(member.name)
                if part.name.startswith('._') or part.suffix not in ('.jpeg','.xml'):
                    continue
                stem = part.stem
                require(member.isfile() and not part.is_absolute() and '..' not in part.parts
                        and re.fullmatch(r'[A-Za-z0-9_-]{1,100}',stem)
                        and 0 < member.size < 4_000_000, 'Invalid archive member')
                data = archive.extractfile(member).read()
                require(len(data)==member.size, 'Truncated archive member')
                if part.suffix=='.jpeg':
                    require(stem not in photos, 'Repeated JPEG identifier')
                    photos[stem] = photo(data,folder)
                else:
                    require(stem not in labels, 'Repeated annotation identifier')
                    labels[stem] = annotation(data,stem),fingerprint(data)
    require(photos.keys()==labels.keys() and len(photos)==COUNT[edition], 'Unpaired AIM records')
    for stem in sorted(photos):
        key,pixels = photos[stem]
        boxes,xml = labels[stem]
        yield pixels,dict(key=key,edition=edition,truth=boxes,xml=xml,id=stem)


def partition(groups):
    """Exclude the whole image if exact pixels have inconsistent labels."""
    accepted, duplicate, across, conflicts = [], [], [], []
    for pixels, items in sorted(groups.items()):
        if len(items)>1:
            duplicate.append(pixels)
            if len({item['edition'] for item in items})>1:
                across.append(pixels)
            if len({item['truth'] for item in items})>1:
                conflicts.append(pixels)
                continue
        accepted.append(min(items,key=lambda item:(item['edition'],item['key'],item['id'])))
    accepted.sort(key=lambda item:(item['edition'],item['key']))
    return accepted,dict(duplicates={k:groups[k] for k in duplicate},
                         cross_edition=across, conflicts=conflicts)


def build(root):
    root = Path(root).resolve(strict=True)
    dest = root/HOME
    require(not dest.is_symlink(), 'Invalid destination')
    with TemporaryDirectory(dir=root,prefix='.aim-') as tmp:
        stage = Path(tmp)/'archive'
        stage.mkdir(mode=0o700)
        images = stage/'images'
        images.mkdir(mode=0o700)
        groups = defaultdict(list)
        for edition in sorted(COUNT):
            for pixels,item in pairs(root/'首分钟补标',edition,images):
                groups[pixels].append(item)
        selected, audit = partition(groups)
        require(selected, 'No unambiguous samples')
        keys = {item['key'] for item in selected}
        require(len(keys)==len(selected), 'Duplicate accepted JPEG')
        for path in images.iterdir():
            if path.stem not in keys:
                path.unlink()
        inputs = [dict(key=r['key'],edition=r['edition'],size=SIZE,file='images/'+r['key']+'.jpg')
                  for r in selected]
        truth = [dict(key=r['key'],truth=r['truth']) for r in selected]
        summary = dict(sources=AIM,counts=COUNT,unique_pixels=len(groups),accepted=len(inputs),
                       boxes=sum(len(item['truth']) for item in truth))
        for name, rows in [('inputs',inputs), ('labels',truth)]:
            raw = serialize(dict(rows=rows))
            (stage/(name+'.json')).write_bytes(raw)
            summary[name] = fingerprint(raw)
        (stage/'report.json').write_bytes(serialize(dict(**summary,**audit)))
        if dest.exists():
            # A rerun is a verification only. Never replace a private review in progress.
            for item in [stage/'inputs.json',stage/'labels.json',stage/'report.json',*images.iterdir()]:
                existing = dest/item.relative_to(stage)
                require(not existing.is_symlink() and not existing.parent.is_symlink()
                        and existing.is_file() and existing.read_bytes()==item.read_bytes(),
                        'Frozen archive differs: '+item.name)
        else:
            stage.rename(dest)
        return dict(**summary,conflicts=len(audit['conflicts']),cross_edition=len(audit['cross_edition']))


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    os.umask(0o077)
    print(json.dumps(build(parser.parse_args().root),sort_keys=True))

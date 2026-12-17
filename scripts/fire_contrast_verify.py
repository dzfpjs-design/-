"""Independent checks against both French positive batches. No model or network."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path

from scripts.fire_external_fetch import save, sha


def verify(root,external,additional,chile=False):
    from PIL import Image
    seen_names=set()
    seen_bytes=set()
    seen_pixels=set()
    def require_distinct(path,expected=None,remember=True):
        byte_hash=sha(path.read_bytes())
        if expected is not None and byte_hash!=expected:
            raise ValueError('Frame mismatch')
        with Image.open(path,formats=['JPEG']) as image:
            pixels=hashlib.sha256(str(image.size).encode()+image.convert('RGB').tobytes()).hexdigest()
        if not remember and (path.name in seen_names or byte_hash in seen_bytes or pixels in seen_pixels):
            raise ValueError('Overlapping control')
        seen_names.add(path.name)
        seen_bytes.add(byte_hash)
        seen_pixels.add(pixels)
    old=(external/'inputs.json').read_bytes()
    lock=json.loads((root/'lock.json').read_bytes())
    if sha(old)!=lock['positive_inputs'] or any(sha((root/k).read_bytes())!=v for k,v in lock['files'].items()):
        raise ValueError('French manifest or inputs changed')
    for r in json.loads(old):
        for f in [r,*r['history']]:
            require_distinct(external/f['file'],f['sha256'])
    extra=(additional/'dates.json').read_bytes()
    groups=json.loads(extra)
    dates={r['day'] for r in groups}
    stems={entry[1] for r in groups for entry in r['images']}
    if any(Path(stem).name!=stem for stem in stems):
        raise ValueError('Unexpected stem')
    for stem in sorted(stems):
        require_distinct(additional/'frames'/(stem+'.jpg'))
    records=json.loads((root/'manifest.json').read_bytes())
    for row in records:
        require_distinct(root/row['file'],row['sha256'],False)
    result=dict(french_lock=sha((root/'lock.json').read_bytes()),extra_dates=sha(extra),
                additional_unique_images=len(stems),additional_days=len(dates),
                french_images=len(records),same_date_as_additional=sum(r['source_date'] in dates for r in records),
                french_short_intervals=sorted(ref['dt'] for r in records for ref in r['history']))
    if chile:
        raw=(root/'gupo.json').read_bytes()
        rows=json.loads(raw)
        if set(r['source_date'] for r in rows)&dates:
            raise ValueError('Unexpected Chilean date overlap')
        for r in rows:
            for f in [r,*r['history']]:
                require_distinct(root/f['file'],f['sha256'],False)
        result.update(gupo_sha256=sha(raw),gupo_groups=len(rows),
            gupo_quadruples=sum(len(row['history'])==3 for row in rows),
            gupo_background_checks=sum(row['same_background'] for row in rows))
    save(root/'audit.json',result)


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    for folder in ('directory','external','additional'):
        parser.add_argument(folder,type=Path)
    parser.add_argument('--chile',action='store_true')
    args=parser.parse_args()
    verify(args.directory,args.external,args.additional,args.chile)

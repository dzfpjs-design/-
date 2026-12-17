"""Additional camera dates, selected before scoring. Labels never determine prior image choice."""
import argparse
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
import json
import os
import zipfile
from PIL import Image

from scripts.fire_external import FRENCH, FORMAT, annotation
from scripts.fire_external_fetch import archive, select, fetch, sha
from scripts.fire_pair_background import checked
from scripts.fire_pair_data import freeze
from scripts.fire_history_transfer import FRENCH_INPUTS


def choose(records, excluded):
    by_date = defaultdict(list)
    for (camera, day, split), seq in sorted(records.items()):
        if day in excluded:
            continue
        seq.sort()
        for t,key,positive in seq:
            if not positive:
                continue
            def before(delay,tolerance):
                return min(((abs(t-v-delay),v,k) for v,k,_ in seq
                            if v<t and abs(t-v-delay)<=tolerance),default=None)
            a,b,minute = before(300,45),before(600,45),before(60,12)
            if not a or not b or not 255<=a[1]-b[1]<=345:
                continue
            stamps = [[t,key],[a[1],a[2]],[b[1],b[2]]]
            if minute:
                stamps.append([minute[1],minute[2]])
            by_date[day].append((t,camera,split,stamps))
            break
    return [dict(day=d,view=v,partition=s,images=q)
            for d,options in sorted(by_date.items()) for t,v,s,q in [min(options)]]


def plan(source, z, photos, previous):
    annotations = select(z,'.txt')
    groups = defaultdict(list)
    omitted = 0
    for key,item in sorted(photos.items()):
        partner,view,stamp = FRENCH.fullmatch(key).groups()
        if stamp[:10] in previous:
            continue
        path = source/'labels'/(key+'.txt')
        raw = path.read_bytes()
        if annotations[key].CRC!=zipfile.crc32(raw):
            raise ValueError('Annotation changed')
        try:
            truth = annotation(raw.decode())
        except ValueError:
            omitted += 1
            continue
        when = datetime.strptime(stamp,FORMAT)
        seconds = int((when-datetime(1970,1,1)).total_seconds())
        groups[partner+'_'+view,stamp[:10],item.filename.split('/')[2]].append((seconds,key,bool(truth)))
    result = choose(groups,previous)
    print('extra dates',len(result),'1m',sum(len(r['images'])==4 for r in result),
          'views',len(set(r['view'] for r in result)),'invalid',omitted,flush=True)
    return result


def collect(source, output, download=False):
    old = json.loads(checked(source/'inputs.json',FRENCH_INPUTS))
    previous = {r['source_date'] for r in old}
    occupied = {x['sha256'] for r in old for x in [r]+r['history']}
    output.mkdir(parents=True,mode=0o700,exist_ok=True)
    if not (source/'archive-central.zip.tail').is_file():
        raise FileNotFoundError('Need the previous metadata snapshot')
    with archive(source) as z:
        photos = select(z,'.jpg')
        groups = plan(source,z,photos,previous)
        freeze(output/'dates.json',groups)
        requested = {key:photos[key] for row in groups for _,key in row['images']}
        if len(requested)>432 or sum(f.compress_size for f in requested.values())>160_000_000:
            raise ValueError('Outside the planned archive')
        if download:
            fetch(output,z,requested,'.jpg')
        rows,annotations = [],[]
        for g in groups:
            for i,(stamp,key) in enumerate(g['images']):
                name = 'frames/'+key+'.jpg'
                path = output/name
                raw = path.read_bytes()
                digest = sha(raw)
                if digest in occupied or zipfile.crc32(raw)!=requested[key].CRC:
                    raise ValueError('Repeated or changed original')
                occupied.add(digest)
                with Image.open(path) as img:
                    size = list(img.size)
                    img.verify()
                rows.append(dict(group=g['view']+'_'+g['day'],site=g['view'].rsplit('-',1)[0],
                                 stamp=stamp,target=i==0,digest=digest,file=name,size=size))
                boxes = annotation((source/'labels'/(key+'.txt')).read_text())
                annotations.append(dict(digest=digest,boxes=boxes))
    freeze(output/'inputs.json',rows)
    freeze(output/'labels.json',annotations)
    print('images',len(rows),Counter(r['partition'] for r in groups))
    print('inputs',sha((output/'inputs.json').read_bytes()))
    print('labels',sha((output/'labels.json').read_bytes()))


if __name__=='__main__':
    os.umask(0o077)
    p = argparse.ArgumentParser(description=__doc__)
    for name in ('source','output'):
        p.add_argument(name,type=Path)
    p.add_argument('--download',action='store_true')
    collect(**vars(p.parse_args()))

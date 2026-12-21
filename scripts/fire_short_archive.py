"""Recover only the high-confidence CITE-R train/validation panels, without reading any test image."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
import os
import re
from shutil import copyfile
import sys
from zipfile import crc32

from scripts import fire_cite_france as manual, fire_external_fetch as source
from scripts.fire_cite_archive import check
from scripts.fire_occurrence_source import digest, publish

PREFIX = 'pyronear2025/data/'
TIME = re.compile(r'(\d{4}[-_]\d\d[-_]\d\d[T_]\d\d[-_:]\d\d[-_:]\d\d)\.jpg$')
ROLES = {'valid_interval': 'primary_interval', 'no_visible_smoke': 'quarantine_positive_candidate'}


def clock(name):
    matched = TIME.search(Path(name).name)
    check(matched, 'Missing image timestamp')
    value = datetime(*map(int, re.split(r'[T_:-]', matched[1])))
    return value.strftime('%Y-%m-%d %H:%M:%S')


def identity(path):
    return path.replace(':', '_')


def lookup(entries, groups):
    index = defaultdict(dict)
    for name in entries:
        if not name.startswith(PREFIX) or not name.endswith('.jpg'):
            continue
        group = identity(name[len(PREFIX):].rsplit('/',1)[0])
        if group not in groups:
            continue
        t = clock(name)
        check(t not in index[group], 'Two source exposures have the same time')
        index[group][t] = name
    return index


def cohort(reviews, entries):
    rows = [v for v in reviews if v['confidence']=='high' and v['manual_decision'] in ROLES]
    groups = {v['video_relpath'] for v in rows}
    index = lookup(entries, groups)
    ordered, labels, seen = {}, {}, set()
    for row in rows:
        group = row['video_relpath']
        split = row['official_split']
        camera = row['camera_id']
        check(split in ('train','val') and group.split('/')[:2]==[split,row['sequence_name']]
              and row['sequence_name'].casefold().replace('_','-')==camera
              and ROLES[row['manual_decision']]==row['recommended_use'], 'Unexpected panel use')
        stamps = row['panel_times'].split('|')
        check(stamps == sorted(set(stamps)) and len(stamps)==int(row['panel_count']) and
              stamps==sorted(t for t in index[group] if stamps[0]<=t<=stamps[-1]),
              'Missing, reordered or unreviewed exposure inside a panel')
        times = [manual.stamp(t) for t in stamps]
        check(all(0<b-a<=120 for a,b in zip(times,times[1:])), 'Discontinuous panel')
        paths = [index[group][t] for t in stamps]
        check(not seen.intersection(paths), 'Same file assigned to two groups')
        seen.update(paths)
        key = digest(('\n'.join(paths)).encode())[:32]
        check(key not in ordered, 'Repeated panel')
        reference = manual.classify(row,times,set(times))
        ordered[key] = dict(time=[t-times[0] for t in times], source=paths)
        labels[key] = dict(split=split,camera=camera,group=group,times=times,**reference)
    check(len(labels)==167 and sum(v['kind']=='primary' for v in labels.values())==75
          and len(seen)==1175, 'Incomplete short-interval cohort')
    return ordered, labels


def catalog(out):
    with source.archive(out) as archive:
        entries = {m.filename:m for m in archive.infolist() if not m.is_dir()}
        check(len(entries)==sum(not m.is_dir() for m in archive.infolist()), 'Duplicate member')
    return entries


def groups(items):
    start, stop, current = 0,0,[]
    for item in sorted(items,key=lambda i:i.header_offset):
        bound = 32768 if item.filename.endswith('.txt') else 4_000_000
        check(0<item.file_size<bound and 0<item.compress_size<bound
              and item.compress_type in (0,8) and not item.flag_bits & 1 and len(item.filename)<360,
              'Unsupported member')
        lo, hi = item.header_offset, min(source.DIRECTORY,item.header_offset+item.compress_size+512)
        if current and (lo>stop+32768 or hi-start>6_000_000):
            yield start,stop,current
            current = []
        if not current:
            start = lo
        current.append(item)
        stop = hi
    if current:
        yield start,stop,current


def fetch(out, selected, caches):
    refs, todo = {}, []
    files = {}
    for item in selected:
        name = item.filename
        is_photo = name.endswith('.jpg')
        path = out/('frames' if is_photo else 'labels')/(digest(name.encode())+Path(name).suffix)
        check(not path.is_symlink(), 'Unexpected cache link')
        files[name] = path
        if not path.is_file() and source.FRENCH.fullmatch(Path(name).stem):
            for cache in caches:
                existing = cache/path.parent.name/Path(name).name
                if existing.is_file() and not existing.is_symlink():
                    data = existing.read_bytes()
                    if len(data)==item.file_size and crc32(data)==item.CRC:
                        source.save(path,data)
                        break
        if not path.is_file():
            todo.append(item)

    def read(batch):
        first,last,items = batch
        content = source.request(out,first,last)
        with source.LOCK:
            previous = archive.fp
            try:
                archive.fp = source.Segment(first,content)
                for item in items:
                    source.save(files[item.filename],archive.read(item))
            finally:
                archive.fp = previous

    batches = list(groups(todo))
    print('pending',len(todo),'files in',len(batches),'requests',flush=True)
    with source.archive(out) as archive, ThreadPoolExecutor(4) as pool:
        jobs = [pool.submit(read,b) for b in batches]
        for n,job in enumerate(as_completed(jobs),1):
            job.result()
            if n%40==0 or n==len(jobs):
                print('completed',n,flush=True)
    for item in selected:
        path = files[item.filename]
        data = path.read_bytes()
        check(len(data)==item.file_size and crc32(data)==item.CRC, 'Cache mismatch')
        if path.suffix=='.jpg':
            check(data[:2]==b'\xff\xd8', 'Invalid JPEG')
        refs[item.filename] = dict(file=path.name, sha256=digest(data))
    return refs


def acquire(folder, out, caches):
    for path in (out, out/'frames', out/'labels'):
        path.mkdir(mode=0o700,exist_ok=True)
        check(not path.is_symlink() and not path.stat().st_mode&0o077, 'Private output required')
    central = 'archive-central.zip.tail'
    if not (out/central).exists():
        copyfile(folder/'人工核验'/central,out/central)
    entries = catalog(out)
    panels, truth = cohort(manual.manual(folder),entries)
    photos = [name for panel in panels.values() for name in panel['source']]
    marks = {n:str(Path(n).parent/'labels'/Path(n).with_suffix('.txt').name) for n in photos}
    available = {photo:name for photo,name in marks.items() if name in entries and entries[name].file_size}
    check(len(available)==639 and sum(n in entries for n in marks.values())==1174, 'Annotation drift')
    publish(out/'selection.json',dict(directory=source.CENTRAL_SHA, entries=panels))
    publish(out/'truth.json',dict(manual=manual.REVIEW,entries=truth,labels=available,
                                  field_evidence=False,acceptance=False))
    refs = fetch(out,[entries[n] for n in photos+list(available.values())],caches)
    publish(out/'images.json',dict(entries={n:refs[n] for n in photos}))
    publish(out/'boxes.json',dict(entries={n:refs[n] for n in available.values()}))
    for key in ('selection','truth','images','boxes'):
        print(key,digest((out/(key+'.json')).read_bytes()))


if __name__ == '__main__':
    os.umask(0o077)
    acquire(Path(sys.argv[1]),Path(sys.argv[2]),list(map(Path,sys.argv[3:])))

"""Pair human labels with the same PyroNear archive, without opening other ZIP entries."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
from datetime import datetime
from io import StringIO
import os
from pathlib import Path
import sys
from zipfile import ZipFile, crc32

from scripts import fire_external_fetch as source
from scripts.fire_occurrence_source import digest, publish

BUNDLE = "CITE-R_reproducibility_v1.0.1.zip"
REFERENCE = "c27636cea9102ca073b7e5792a4cf554d6880c20dd5273eb82213c29b38ce5ed"
CSV = {
    "figlib_heldout_onset_primary_v3": "3ae3ea42b1cbe82bcce0e56a7e560556ae8333ed80642874d89b5abea6c1855d",
    "figlib_verified_negative_review": "a73af8d90d1aa88be8d82ae52ad5d363069ba4de3035224506218f2f6a684122",
}


def check(test, why):
    if not test:
        raise ValueError(why)


def sources(folder):
    path = folder/BUNDLE
    check(not path.is_symlink() and digest(path.read_bytes()) == REFERENCE, 'Review bundle changed')
    with ZipFile(path) as z:
        for name, pin in CSV.items():
            raw = z.read('CITE-R_eval_protocol_bundle/protocols/figlib/'+name+'.csv')
            check(digest(raw)==pin, 'Protocol changed')
            for row in csv.DictReader(StringIO(raw.decode('utf-8-sig'))):
                if name.endswith('review'):
                    if row['manual_decision']!='verified_no_smoke':
                        continue
                    label = 'negative'
                    split = row['official_split']
                else:
                    check(row['manual_decision']=='valid_onset_interval' and
                          row['model_outputs_used_for_review']==row['official_temporal_labels_visible_to_reviewer']=='FALSE'
                          and row['confidence']=='high', 'Unverified human boundary')
                    label = 'positive'
                    split = row['original_official_split']
                group = split+'/'+row['sequence_name']
                check(split in ('test','train','val') and group==row.get('video_relpath',group), 'Wrong roll')
                yield group,label,row


def stamp(name):
    return datetime.strptime(name[-23:-4],'%Y_%m_%dT%H_%M_%S')


def catalog(z):
    groups = defaultdict(list)
    for i in z.infolist():
        parts = Path(i.filename).parts
        if parts[-1].startswith('hpwren_figlib_') and parts[-1].endswith('.jpg'):
            check(len(parts)==5 and parts[:2]==('pyronear2025','data')
                  and not i.flag_bits&1 and i.compress_type in (0,8) and
                  0 < i.file_size < 16_000_000 and len(i.filename)<300, 'Unknown image member')
            groups['/'.join(parts[2:4])].append(i)
    return {g:sorted(v,key=lambda i:stamp(i.filename)) for g,v in groups.items()}


def member(group):
    return digest(group.encode())[:32]


def observation(label, row, items):
    names = [Path(i.filename).name for i in items]
    dates = [stamp(name) for name in names]
    check(dates and dates==sorted(set(dates)), 'Repeated wall clock')
    t = [int((d-dates[0]).total_seconds()) for d in dates]
    if label=='negative':
        check(len(items)==int(row['timestamped_frames'])==int(row['frame_count'])
              and max(b-a for a,b in zip(t,t[1:]))==float(row['max_gap_sec'])
              and abs(t[-1]-float(row['duration_min'])*60)<.04, 'Unverified negative length')
        return t, None
    indices = []
    for side in ('L','R'):
        name = row[side+'_frame']
        i = names.index(Path(name).name)
        check(name==row['video_relpath']+'/'+names[i] and dates[i].isoformat()==row[side+'_timestamp'],
              'Human frame differs from member')
        indices.append(i)
    left,right = indices
    offset = left-int(row['L_group_frame_index'])
    check(left<right and t[right]-t[left]==int(row['interval_seconds'])
          and offset==right-int(row['R_group_frame_index']) and
          offset==max([0]+[i+1 for i in range(left) if t[i+1]-t[i]>120]), 'Unresolved onset interval')
    return t, indices


def verified_jpeg(path, item):
    check(path.is_file() and not path.is_symlink() and path.stat().st_size==item.file_size, 'Archive file changed')
    data = path.read_bytes()
    check(data[:2]==b'\xff\xd8' and crc32(data)==item.CRC, 'JPEG does not match directory')
    return digest(data)


def get_images(folder, items):
    dest = folder/'frames'
    names = [digest(i.filename.encode())+'.jpg' for i in items]
    if any(not (dest/n).is_file() for n in names):
        lo = min(i.header_offset for i in items)
        hi = max(i.header_offset+i.compress_size+512 for i in items)
        raw = source.request(folder,lo,hi)
        # Use a separate file cursor per reader. ZipFile checks the local filename and CRC.
        with source.archive(folder) as z:
            original = z.fp
            try:
                z.fp = source.Segment(lo,raw)
                for item,name in zip(items,names,strict=True):
                    if not (dest/name).exists():
                        source.save(dest/name,z.read(item))
            finally:
                z.fp = original
    return [dict(file=name,sha256=verified_jpeg(dest/name,i)) for i,name in zip(items,names,strict=True)]


def acquire(root, folder):
    from shutil import copyfile
    check(not folder.is_symlink() and not folder.stat().st_mode&0o077,'Private directory required')
    central = 'archive-central.zip.tail'
    if not (folder/central).exists():
        copyfile(root/'外部烟羽'/central,folder/central)
    (folder/'frames').mkdir(mode=0o700,exist_ok=True)
    check(not (folder/'frames').is_symlink(), 'Unsafe output folder')
    with source.archive(folder) as z:
        groups = catalog(z)
    inputs, keys = {}, {}
    for group,label,row in sources(folder):
        items = groups[group]
        times, lr = observation(label,row,items)
        key = member(group)
        check(key not in keys,'Repeated group')
        inputs[key] = dict(group=group, label=label, lr=lr)
        keys[key] = dict(time=times, source=[i.filename for i in items])
    check(len(keys)==149 and sum(len(v['time']) for v in keys.values())==11835, 'Incomplete review cohort')
    publish(folder/'boundaries.json',dict(csv=CSV,entries=inputs))
    publish(folder/'selection.json',dict(directory=source.CENTRAL_SHA,entries=keys))
    print('selected',len(keys),flush=True)
    errors = []
    with ThreadPoolExecutor(4) as pool:
        refs = {pool.submit(get_images,folder,groups[v['group']]):k for k,v in inputs.items()}
        for n,future in enumerate(as_completed(refs),1):
            k = refs[future]
            try:
                keys[k]['frames'] = future.result()
            except (OSError,RuntimeError,ValueError) as exc:
                errors.append((k,type(exc).__name__,str(exc)[:72]))
                print('gap',errors[-1],flush=True)
            if n%15==0:
                print(n,'of',len(keys),len(errors),'gaps',flush=True)
    check(not errors,'Incomplete archive, resume with original directory')
    publish(folder/'frames.json',dict(directory=source.CENTRAL_SHA,entries=keys))
    print(digest((folder/'frames.json').read_bytes()))


if __name__ == '__main__':
    os.umask(0o077)
    acquire(*(Path(x) for x in sys.argv[1:]))

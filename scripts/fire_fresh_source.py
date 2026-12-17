"""Select additional FIgLib dates using PyroNear's separate public annotation archive."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
import json
import os
import re
from zoneinfo import ZoneInfo

from scripts import fire_external_fetch as hf
from scripts.fire_corpus import BASE, SEEN, FILTER, request, sha, save
from scripts.fire_pair_data import catalog

OLD_DATES='60d34d0ba68072fc72f53f3ed6043c227f9e08ae1a4511d222286112adac4912'
NAME=re.compile(r'20\d{6}_[A-Za-z0-9_-]+')
LABEL=re.compile(r'hpwren_figlib_[A-Za-z0-9-]+_(\d{4}_\d\d_\d\dT\d\d_\d\d_\d\d)')


def require(ok,why):
    if not ok:
        raise ValueError(why)


def read(path):
    return json.loads(path.read_bytes())


def freeze(path,data):
    if path.exists():
        require(read(path)==data,'Changed file: '+path.name)
        return
    save(path,data)


def prior(root):
    corpus=root/'样本库'
    dates={entry.name[:8] for entry in (corpus/'frames').iterdir()}
    require(sha(','.join(sorted(dates)).encode())==OLD_DATES,'Review prior inventory changes')
    dates |= SEEN
    for name in ('development','holdout','manifest'):
        dates.update(row['group'][:8] for row in read(corpus/(name+'.json')))
    for name in ('train','valid','test','unseen_date','preflight'):
        dates.update(row['group'][:8] for row in read(root/'烟羽专用训练'/(name+'.json')))
    return dates


def clock(match):
    # The clock convention is additionally checked against FIgLib's full
    # timestamp set and the pixels of the public release before publication.
    return int(datetime.strptime(match[1],'%Y_%m_%dT%H_%M_%S').replace(
        tzinfo=ZoneInfo('Europe/Paris')).timestamp())


def archive(root):
    source=root/'外部烟羽'
    require((source/'archive-central.zip.tail').is_file(),'Missing previously frozen ZIP directory')
    return hf.archive(source)


def candidates(root,archive):
    corpus=root/'样本库'
    seen=prior(root)
    bad=set()
    for suffix in ('mislabeled_fires','night_fires'):
        bad.update((corpus/'labels'/('anshumand-'+suffix+'.txt')).read_text().split())
    for name in ('mislabeled','night','black_and_white'):
        bad.update((root/'盲测'/'ustc-labels'/(name+'.txt')).read_text().split())
    groups={}
    for item in archive.infolist():
        path=Path(item.filename)
        if not (path.name.startswith('hpwren_figlib_') and path.suffix=='.txt'):
            continue
        group=path.parts[3]
        if (not NAME.fullmatch(group) or group[:8] in seen or group in bad
                or re.search(FILTER,group.lower()) or group.endswith('-m')):
            continue
        match=LABEL.fullmatch(path.stem)
        require(match and path.parts[:2]==('pyronear2025','data')
                and path.parts[2] in ('train','test','val') and len(path.parts)==6
                and path.parts[-2]=='labels' and item.compress_type in (0,8)
                and not item.flag_bits&1 and max(item.file_size,item.compress_size)<32768,
                'Invalid archive member')
        stamp=clock(match)
        group_labels=groups.setdefault(group,{})
        require(stamp not in group_labels,'Repeated clock')
        group_labels[stamp]=item
    return groups


def prepare(root,work):
    work.mkdir(exist_ok=True,parents=True)
    private=work/'truth'
    private.mkdir(exist_ok=True)
    hf.CAP=12_000_000
    if not (private/'budget.json').exists():
        save(private/'budget.json',0)
    z=archive(root)
    groups=candidates(root,z)
    freeze(private/'groups.json',sorted(groups))
    print('candidate groups',len(groups),flush=True)
    def fetch(group):
        target=private/group
        target.mkdir(exist_ok=True)
        try:
            if not (target/'index.html').exists():
                old=root/'样本库'/'catalog'/group/'index.html'
                if old.exists():
                    hf.save(target/'index.html',old.read_bytes())
                else:
                    request(BASE+group+'/index.html',target/'index.html')
            frames=catalog((target/'index.html').read_text())
            if not (target/'labels.json').exists():
                labels=groups[group]
                start=min(i.header_offset for i in labels.values())
                end=max(i.header_offset+i.compress_size+384 for i in labels.values())
                require(0<end-start<=200000,'Label block too large')
                block=hf.request(private,start,end)
                with hf.LOCK:
                    z.fp=hf.Segment(start,block)
                    data={str(t):z.read(item).decode('ascii') for t,item in labels.items()}
                save(target/'labels.json',data)
            data=read(target/'labels.json')
            num=sum(str(f['stamp']) in data for f in frames.values())
            return [group,len(frames),len(data),num]
        except Exception as exc:
            return [group,type(exc).__name__,str(exc)[:90]]
    with ThreadPoolExecutor(max_workers=4) as pool:
        rows=[]
        for row in pool.map(fetch,sorted(groups)):
            rows.append(row)
            save(private/'progress.json',rows)
            print(*row,flush=True)


if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('work',type=Path)
    prepare(**vars(parser.parse_args()))

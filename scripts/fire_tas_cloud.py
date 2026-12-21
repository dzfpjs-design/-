"""Inspect delayed cloud masks at the original cells, without changing thermal decisions."""
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from datetime import datetime
import os
from pathlib import Path
import sys

from scripts import fire_nsw_mask as mask, fire_nsw_mask_source as source
from scripts.fire_nsw_archive import directory, require
from scripts.fire_occurrence_source import digest, publish, verified_json

RESULTS = ('3f05b44e800a3628a8793dd5bd4192e02f4107acf68b5806ebb083c4bd301d18',
           'aa0b67a3845b5d1056152a81dd9f507389ac4e5d25c86e90fb7072b4c7d9e279')


def selection(folders):
    slots = {}
    for path,pin in zip(folders,RESULTS,strict=True):
        data = verified_json(path/'comparison.json',pin)
        actual = verified_json(path/'predictions.json',data['predictions'])
        for row in data['rows']:
            identity = row['key']
            frame = actual['rows'][identity]['current']
            if not frame.get('observed_at') or not frame.get('pixel'):
                continue
            x,y = frame['pixel']
            slot = datetime.fromisoformat(row['slot'])
            satellite = int(row['satellite'][-1])
            key = str(satellite)+slot.strftime('%Y%m%d%H%M')
            group = slots.setdefault(key,{})
            require(identity not in group and 1<=x<=5500 and 1<=y<=5500 and
                    row['slot']==slot.isoformat(),'Unpaired scan')
            group[identity] = dict(slot=row['slot'],satellite=satellite,x=x,y=y,
                                   observed_at=frame['observed_at'],b13_at=frame['observed13_at'],
                                   latitude=frame['latitude'],longitude=frame['longitude'])
    return slots


def index(folder,slots,download):
    catalog = directory(folder/'catalog')

    def one(key):
        path = catalog/(key+'.xml')
        require(not path.is_symlink(),'Linked inventory')
        if download and not path.exists():
            base,prefix,_ = source.target(key)
            raw = source.read_bytes(base+'?list-type=2&prefix='+prefix,65536)
            source.parse(key,raw)
            with path.open('xb') as f:
                f.write(raw)
        raw = path.read_bytes()
        return dict(index=digest(raw),product=source.parse(key,raw))

    keys = sorted(slots)
    with ThreadPoolExecutor(4) as pool:
        entries = dict(zip(keys,pool.map(one,keys),strict=True))
    publish(folder/'inventory.json',dict(sources=RESULTS,entries=entries,slots=slots))
    return entries


def run(folders,folder,download=False):
    slots = selection(folders)
    directory(folder/'pages')
    entries = index(folder,slots,download)
    jobs = [(folder,k,entry,slots[k],download) for k,entry in entries.items() if entry['product']]
    values,pages = {},{}
    with ProcessPoolExecutor(5) as pool:
        for k,items,hashes in pool.map(mask.extract,jobs):
            require(items.keys()==slots[k].keys() and not items.keys() & values.keys(),'Wrong scan geometry')
            values.update(items)
            pages[k] = hashes
            print(len(pages),len(jobs),flush=True)
    publish(folder/'masks.json',dict(inventory=digest((folder/'inventory.json').read_bytes()),
                                     records=values,pages=pages,acceptance=False,field_evidence=False))
    print('scans',len(slots),'points',len(values),digest((folder/'masks.json').read_bytes()))


if __name__=='__main__':
    os.umask(0o077)
    run(list(map(Path,sys.argv[1:3])),directory(sys.argv[3]),download=sys.argv[4:]==['--fetch'])

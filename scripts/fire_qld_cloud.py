"""Post-scan cloud evidence for the Queensland development year. No target relabelling."""
from collections import Counter,defaultdict
from concurrent.futures import ThreadPoolExecutor, ProcessPoolExecutor
from datetime import datetime
from multiprocessing import get_context
import os
from pathlib import Path
import sys

from scripts import fire_nsw_mask_source as source, fire_nsw_mask as mask
from scripts.fire_nsw_archive import directory, require
from scripts.fire_occurrence_source import digest, publish, verified_json
from scripts.fire_qld_polar import OFFLINE

PANELS = '795e32e88661f428626eb1cca275b7c74881b5bda309e0d71ddca9908eca405f'


def stamp_key(text):
    slot = datetime.fromisoformat(text)
    require(slot.year==2023,'Only the historical development year is open')
    return '9'+slot.strftime('%Y%m%d%H%M')


def inventory(out,online):
    folder = directory(out/'cloud')
    catalog = directory(folder/'catalog')
    group = verified_json(out/'panels.json',PANELS)['partitions']['development']
    keys = sorted({stamp_key(c['slot']) for c in group['items']})

    def one(k):
        path = catalog/(k+'.xml')
        require(path.resolve()==path.absolute(),'Linked cloud index')
        if online and not path.exists():
            base,prefix,_ = source.target(k)
            raw = source.read_bytes(base+'?list-type=2&prefix='+prefix,65536)
            source.parse(k,raw)
            with path.open('xb') as f:
                f.write(raw)
        raw = path.read_bytes()
        return dict(index=digest(raw), product=source.parse(k,raw))
    with ThreadPoolExecutor(3) as pool:
        entries = dict(zip(keys,pool.map(one,keys),strict=True))
    publish(folder/'inventory.json',dict(panels=PANELS,entries=entries,**OFFLINE))
    print('cloud inventory',len(keys),sum(bool(v['product']) for v in entries.values()),
          digest((folder/'inventory.json').read_bytes()),flush=True)
    return entries


RESULT = '87b07190377f4147dcc927a6bd1334d5f214e7779c8e0387ddf37fe95ac61e1d'
INDEX = '573fbae9fa4386c0e9774d0ea011b49160f886d9e239683b28d356f631520c91'


def observations(out):
    report = verified_json(out/'results.json',RESULT)
    frames = verified_json(out/'predictions.json',report['predictions'])['records']
    require(frames.keys()==report['records'].keys(),'Different observations')
    slots = defaultdict(dict)
    for k,ref in report['records'].items():
        frame = frames[k]['current']
        if frame.get('pixel') and frame.get('observed_at') and frame.get('observed13_at'):
            x,y = frame['pixel']
            key = stamp_key(ref['slot'])
            slots[key][k] = dict(slot=ref['slot'],satellite=9,x=x,y=y,observed_at=frame['observed_at'],
                    b13_at=frame['observed13_at'],latitude=frame['latitude'],longitude=frame['longitude'])
    return report['records'],slots


def run(out,download=False):
    rows,slots = observations(out)
    folder = out/'cloud'
    directory(folder/'pages')
    available = verified_json(folder/'inventory.json',INDEX)['entries']
    require(set(slots)<=available.keys(), 'Unknown cloud slot')
    jobs = [(folder,k,available[k],slots[k],download) for k in sorted(slots) if available[k]['product']]
    pages,values = {},{}
    with ProcessPoolExecutor(5,mp_context=get_context('spawn')) as pool:
        for k,items,pins in pool.map(mask.extract,jobs):
            require(items.keys()==slots[k].keys() and not items.keys() & values.keys(), 'Incomplete match')
            values.update(items)
            pages[k] = pins
            print('verified cloud slots',len(pages),len(jobs),flush=True)
    statuses = {}
    for k,row in rows.items():
        if k in values:
            statuses[k] = values[k]
        else:
            key = stamp_key(row['slot'])
            require(not available[key]['product'] or k not in slots[key], 'Unaccounted pixel')
            statuses[k] = dict(mask='missing_band' if k not in slots[key] else 'missing_product')
    publish(folder/'postcheck.json',dict(source=RESULT,index=INDEX,items=statuses,pages=pages,**OFFLINE))
    print('masks',Counter(v['mask'] for v in statuses.values()))
    print('summary',digest((folder/'postcheck.json').read_bytes()))


if __name__=='__main__':
    os.umask(0o077)
    require(sys.argv[2:] in ([],['--inventory'],['--download']),'Unexpected arguments')
    if sys.argv[2:]==['--inventory']:
        inventory(Path(sys.argv[1]),True)
    else:
        run(Path(sys.argv[1]),bool(sys.argv[2:]))

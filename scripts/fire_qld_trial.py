"""Fixed-cell inference for the development year only. Never open the reserved image set."""
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
import json
from multiprocessing import get_context
import os
from pathlib import Path
import sys

from generic_agents import fire_hsd
from scripts import fire_qld_panels as panels, fire_nsw_compare as study, fire_tas_replay as replay
from scripts.fire_nsw_archive import directory, require
from scripts.fire_occurrence_source import digest, publish, verified_json
from scripts.fire_qld_cloud import PANELS
from scripts.fire_qld_polar import OFFLINE


def check_archive(out,stage,pin):
    """Verify the transfer, including recorded gaps. No decoding or inference."""
    plan = verified_json(out/'panels.json',PANELS)
    folder = out/stage
    data = verified_json(folder/'scans.json',pin)
    require(data['plan']==PANELS and data['stage']==stage and
            plan['program']==digest(Path(panels.__file__).read_bytes()), 'Foreign archive')
    panel = plan['partitions'][stage]
    urls = panel['files']
    require(panels.sources(panel['items'])==urls and urls.keys()==data['files'].keys(),
            'Missing planned exposure')
    for name,url in urls.items():
        p,side = folder/name,folder/(name+'.source')
        require(p.resolve()==p.absolute() and side.resolve()==side.absolute(), 'Unexpected file link')
        sha = data['files'][name]
        if sha is None:
            require(not p.exists() and not side.exists(), 'Unfrozen replacement')
        else:
            require(0<p.stat().st_size<=fire_hsd.MAX_COMPRESSED_BYTES
                    and digest(p.read_bytes())==sha
                    and json.loads(side.read_bytes())==dict(url=url,sha256=sha,size=p.stat().st_size),
                    'Changed archived scan')
    require({p.name for p in folder.glob('*.bz2')}=={n for n,v in data['files'].items() if v},
            'Foreign image')
    return plan


def cases(panel):
    targets,labels = {},{}
    for row in panel['items']:
        when = datetime.fromisoformat(row['slot'])
        require(when.year==row['year']==2023 and row['satellite']=='H09', 'Reserved year')
        for control,item in ((False,row),(True,row['control'])):
            if not item:
                continue
            x,y = item['pixel']
            pt = fire_hsd._coordinates(x,y)
            require(fire_hsd._pixel(*pt)==fire_hsd._pixel(item['lat'],item['lon'])==(x,y)
                    and y==row['pixel'][1] and fire_hsd.segment_number(*pt)==row['segment'],
                    'Position mismatch')
            key = digest(f'{when.isoformat()}/{x}/{y}'.encode())
            require(key not in targets,'Repeated exposure')
            targets[key] = (when,pt)
            group = 'control' if control else row['role']+('_near_heat' if 'outside' in row else '')
            labels[key] = dict(group=group,slot=row['slot'],polar=row['polar'],
                               center_inside=None if control else row['center_inside'],
                               same_area=None if control else row['same_area'],object_id=row['object_id'])
    return targets,labels


def score(work):
    folder,key,(slot,point) = work
    require(folder.name=='development' and slot.year==2023 and folder.resolve()==folder.absolute(),
            'Not an open observation')
    return replay.sample((folder,key,(slot,point),{}))


def compare(meta,row):
    result = replay.outcome(meta,row)
    # The reference research screen permits suspect observations. A station
    # can distinguish an explicit negative from unavailable or unconfirmed data.
    result['primary'] = row['current']['anomaly'] if result['eligible'] else None
    for method in ('repeat','rising'):
        if not result['paired'] and result['primary'] is not True:
            result[method] = None
    return result


def summary(rows):
    return dict(total=len(rows), paired=sum(r['paired'] for r in rows),
                quality=Counter(r['quality'] for r in rows),
                eligible=sum(r['eligible'] for r in rows),
                **{m:dict(positive=sum(r[m] is True for r in rows),
                          negative=sum(r[m] is False for r in rows),
                          unknown=sum(r[m] is None for r in rows)) for m in study.RULES})


def run(out,pin,verify=False):
    # Selection is independent of predictions. Scores are frozen before the join.
    plan = check_archive(out,'development',pin)
    actual = json.loads(json.dumps(study.rules()))
    expected = plan['rules']
    dest = out
    if verify:
        # The updated decoder makes the reason for an unusable pair explicit.
        # Verify byte-for-byte agreement of the scores with the frozen comparison.
        require(expected['files']['fire_hsd.py']=='63f068c846a9b0a9daac0f34c962a9f7468f158a60548a7533f106ff4a17f8b6',
                'Unknown reference decoder')
        expected['files']['fire_hsd.py']='3f61ea971dcaed4cc51e51a3938beb82af2ad0ffee4908b1d2e566562e3cf61b'
        dest = directory(out/'rechecked')
    require(expected==actual, 'Detector policy changed')
    targets,meta = cases(plan['partitions']['development'])
    rules = dict(panels=PANELS,images=pin,code={Path(m).name:digest(Path(m).read_bytes())
                 for m in (__file__,replay.__file__)}, **OFFLINE)
    publish(dest/'protocol.json',dict(rules,detector=actual))
    folder = out/'development'
    with ProcessPoolExecutor(4,mp_context=get_context('spawn')) as pool:
        rows = list(pool.map(score,[(folder,k,targets[k]) for k in sorted(targets)]))
    predictions = {row['key']:row for row in rows}
    require(predictions.keys()==targets.keys() and len(rows)==len(meta),'Unpaired result')
    publish(dest/'predictions.json',dict(protocol=digest((dest/'protocol.json').read_bytes()),
                                       records=predictions,**OFFLINE))
    results = {k:compare(meta[k],row) for k,row in predictions.items()}
    groups = {g:summary([r for r in results.values() if r['group']==g])
              for g in sorted({row['group'] for row in results.values()})}
    publish(dest/'results.json',dict(predictions=digest((dest/'predictions.json').read_bytes()),
                                    summary=groups,records=results,**OFFLINE))
    if verify:
        old = verified_json(out/'results.json',
            '87b07190377f4147dcc927a6bd1334d5f214e7779c8e0387ddf37fe95ac61e1d')
        saved = verified_json(out/'predictions.json',old['predictions'])
        require(saved['records']==predictions and old['records']==results and old['summary']==groups,
                'Change in signal, pixels or observation status')
        print('identical observations',len(results))
    for group,r in groups.items():
        print(group,r['total'],r['eligible'],r['paired'],r['primary'],r['repeat'])
    print('results',digest((dest/'results.json').read_bytes()))


if __name__=='__main__':
    os.umask(0o077)
    require(sys.argv[3:] in ([],['--verify']), 'Unexpected arguments')
    run(Path(sys.argv[1]),sys.argv[2],bool(sys.argv[3:]))

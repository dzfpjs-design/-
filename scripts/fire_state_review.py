"""Build a private visual review of timing, eligibility and first acceptable single-crop responses."""
from collections import defaultdict
from hashlib import sha256
from datetime import datetime
from pathlib import Path
from statistics import median
from zoneinfo import ZoneInfo
from urllib.parse import quote
import argparse
import json
import math
import os

from scripts.fire_bench_report import replay_inputs
from scripts.fire_single_crop import propose, accepted
from scripts.fire_state_archive import save, verify, store
from scripts.fire_state_link import audit, CLOCK, GROUPS, RESPONSES

PLAN='a90b8d489de9471264c98913557e3ad0da22105f68ad2d055967dfd9071a3c6d'
CROPS='fd723ced9c7496ce78b89a1c6378138cb12abc9a087abc887ec24f5eae8df885'
LINKS='25698c37f6074a797e885341efd079eaa326cbd2ff9000cbbcacd08a9577ce8c'
GROUP_OMITTED='20190715_MLOSouth2_lo-s-mobo-c'
LOCAL=ZoneInfo('America/Los_Angeles')


def confirmed(rows,plan,result):
    scheduled=[(v['sha256'],loc) for v in rows if (loc:=propose(v['prediction']))]
    if (result['plan']!=PLAN or plan['proposals']!=[[k,list(loc)] for k,loc in scheduled]
            or [v['key'] for v in result['results']]!=[k for k,_ in scheduled]
            or len({k for k,_ in scheduled})!=len(scheduled)):
        raise ValueError('Missing, duplicate or misaligned crop result')
    return {rec['key']:dict(rec,confirmed=accepted(loc,rec))
            for (_,loc),rec in zip(scheduled,result['results'],strict=True)}


def summary(sequence):
    total=[f for item in sequence for f in item]
    extra=[f for f in total if f['extra'] is not None]
    costs=sorted(v['extra']['cost_ms'] for v in extra)
    output=dict(groups=len(sequence),frames=len(total),calls=len(extra),
                cost_median=median(costs) if costs else None,
                cost_p95=costs[math.ceil(len(costs)*.95)-1] if costs else None,
                new_frames=sum(v['extra']['confirmed'] for v in extra))
    for label in ('baseline','combined'):
        hits=[[f['t'] for f in group if f['alarm'] or
               (label=='combined' and f['extra'] and f['extra']['confirmed'])] for group in sequence]
        # Earlier responses are counted separately, never re-credited to the ignition.
        output[label]=dict(before=sum(any(t<0 for t in group) for group in hits),
            before_frames=sum(t<0 for group in hits for t in group),
            first_under_60=sum(bool(x) and 0<=min(x)<60 for x in hits),
            first_at_60=sum(bool(x) and min(x)==60 for x in hits),
            first_within_600=sum(bool(x) and 0<=min(x)<=600 for x in hits))
    return output


def read_archive(root):
    base=root/'事故核对'
    folder=base/'单次放大'
    photos=root/'样本库'
    trial=root/'盲测/blind-v1'
    items=list(replay_inputs(photos/'manifest.json',trial))
    plan=verify((folder/'plan.json').read_bytes(),PLAN)
    if sha256((trial/'results.json').read_bytes()).hexdigest()!=plan['benchmark']:
        raise ValueError('Full-frame predictions changed')
    estimates=confirmed(items,plan,verify((folder/'results.json').read_bytes(),CROPS))
    frames=defaultdict(list)
    for row in items:
        pred=row['prediction']
        path=(photos/row['file']).resolve()
        if not path.is_relative_to(photos.resolve()) or sha256(path.read_bytes()).hexdigest()!=row['sha256']:
            raise ValueError('Changed camera image')
        extra=estimates.get(row['sha256'])
        frames[row['group']].append(dict(t=row['t'],stamp=row['timestamp'],
            src=quote(row['file'],safe='/_-.'),clock=datetime.fromtimestamp(row['timestamp'],LOCAL).strftime('%H:%M:%S'),
            alarm=pred['primary_or_review'],box=pred['review_box'],extra=extra,
            score=pred['yolo11n'],aux=pred['yolov8s'],sha=row['sha256']))
    eligibility=verify((base/'隔离审计/eligibility.json').read_bytes(),GROUPS)['rows']
    selected={v['group']:v for v in eligibility if v['split']=='manifest'}
    if set(frames)!=set(selected)|{GROUP_OMITTED} or GROUP_OMITTED in selected:
        raise ValueError('Unexpected change in excluded incident membership')
    strict={key for key,v in selected.items() if v['eligible']}
    state=verify((base/'州记录/关联.json').read_bytes(),LINKS)
    if json.loads(json.dumps(audit(root)))!=state:
        raise ValueError('Independent state links changed')
    links={v['group']:v for v in state['rows']}
    clocks={c['group']:c for c in verify((base/'一手摄影/clock.json').read_bytes(),CLOCK)}
    prior=verify((base/'WFIGS-geo/responses-with-history.json').read_bytes(),RESPONSES)
    comparison={v['group']:v for v in prior['all']['details']}
    cohorts=dict(raw=set(frames),corrected=set(selected),isolated=strict,
                 state={g for g,v in links.items() if v['pair']},
                 screened={g for g,v in links.items() if v['strict']})
    overview={key:summary([frames[g] for g in sorted(members)]) for key,members in cohorts.items()}
    records=[]
    for g,m in selected.items():
        photoset=sorted(frames[g],key=lambda f:f['t'])
        link=links.get(g)
        clock=clocks.get(g)
        identifier=m['fire_id']
        if not g.startswith(identifier+'_'):
            raise ValueError('Unexpected group name')
        records.append(dict(name=identifier[9:],date=identifier[:8],view=g[len(identifier)+1:],
                            camera=clock['camera'] if clock else None,group=g,
                            frames=photoset,link=link,eligible=m['eligible'],prior=comparison[g]))
    return overview,records


def publish(root):
    overview,records=read_archive(root)
    out=root/'事故核对/州记录'
    print('summary',save(out/'单次放大核对.json',overview))
    template=Path(__file__).with_name('fire_state_review.html').read_text()
    raw=json.dumps(records,ensure_ascii=False,separators=(',',':'),allow_nan=False)
    content=template.replace('__CASES__',raw.replace('<','\\u003c'))
    store(out/'林火历史画面核对.html',content.encode())


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    args=parser.parse_args()
    os.umask(0o077)
    publish(args.root.resolve())

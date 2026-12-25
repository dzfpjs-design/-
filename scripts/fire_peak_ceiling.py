"""Development-only ceilings. Known labels can describe lost opportunities, never make decisions."""
from collections import defaultdict
from pathlib import Path
import argparse
import os

from scripts import fire_cite_window as clock, fire_peak_rank as rank
from scripts import fire_peak_score as score, fire_secondary_score as previous
from scripts.fire_semantic_inputs import digest, load, require, store

STEPS = ('clock','label','unobstructed','eligible','top','original','reflected','merged','local','three')


def stages(incident,at,first_labelled,eligible,banks,groups,refs):
    # A tie with a wrong or unconfirmed existing first message cannot be repaired.
    possible = first_labelled and at<=incident['first_deadline']
    free = possible and not incident['prior_prompt'] and (incident['first'] is None or at<incident['first'])
    open_frame = free and eligible
    peaks = score.oracle(banks,refs)
    overlap = lambda b:any(clock.iou(b,r)>=.5 for r in refs)
    merged = any(overlap(k['box']) for k in groups)
    local = any(overlap(k['box']) and k['local']>=0 for k in groups)
    delivered = score.choose(groups,'three',[])
    return dict(clock=at<=incident['first_deadline'],label=possible,unobstructed=free,
                eligible=open_frame,top=open_frame and peaks['2x1'],
                original=open_frame and peaks['2x3'],reflected=open_frame and peaks['4x3'],
                merged=open_frame and merged,local=open_frame and local,
                three=open_frame and bool(delivered and overlap(delivered['box'])))


def run(root,work,out,pin):
    path = out/'relative.json'
    raw = load(path if path.is_file() and digest(path.read_bytes())==pin else out/'results.json',pin)
    require(raw['code']==digest(Path(score.__file__).read_bytes()),'Old metrics')
    cases,_,banks,areas,_ = rank.read(root,work,out,raw['scores'])
    tables = clock.opened(root/'首烟与连续值守实测-0130/人工核验')
    labels = clock.annotations(root/'同机位连续观测与火场时延-0213/端点标注',tables)
    first = clock.verified_json(root/'固定机位位移与烟雾时序-0207/早期对比/expert-summary.json',clock.FIRST)
    joins = clock.verified_json(root/'火场反查与同刻前序-0204/joins.json',clock.JOINS)
    events = defaultdict(list)
    for key,(item,_,votes,_) in tables.items():
        identity = joins['views'].get(item['name'],{}).get('id')
        if not identity or item['role']!='onset':
            continue
        rows = cases['camera/'+key]
        blank = [(None,{'existing':False}) for _ in rows]
        view,_ = previous.view(rows,blank,'existing',item,votes,labels[key],first['results'][key]['first_boxes'])
        pos, = [i for i,x in enumerate(rows) if x['onset']==0]
        events[identity].append((view,f'camera/{key}/{pos}',labels[key]['R']))
    baseline = raw['results']['existing']['events']
    require(sum(map(len,events.values()))==45 and len(events)==len(baseline)==29,'Incomplete incident set')
    output = {}
    for k,views in events.items():
        incident = clock.incident([v[0] for v in views],'temporal')
        require(incident==baseline[k],'Different baseline event')
        if not incident['common']:
            continue
        incident['first_deadline'] = min(v[0]['L'] for v in views)+60
        existing = incident['common_located']
        tests = [stages(incident,v['R'],v['right_box'],key in areas,banks[key],areas.get(key,[]),refs)
                 for v,key,refs in views]
        output[k] = dict(conflict=incident['conflict'],existing=existing,
                         opportunities={s:existing or any(t[s] for t in tests) for s in STEPS})
    require(len(output)==21 and sum(v['existing'] for v in output.values())==4,'Changed comparison set')
    totals = {}
    for group in ('common','undisputed'):
        rows = [v for v in output.values() if group=='common' or not v['conflict']]
        totals[group] = dict(n=len(rows),existing=sum(x['existing'] for x in rows),
                             **{s:sum(x['opportunities'][s] for x in rows) for s in STEPS})
    print(totals)
    return store(out/('relative-ceiling.json' if raw['changes'] else 'ceiling.json'),
                 dict(source=pin,code=digest(Path(__file__).read_bytes()),
            truth_used=True,acceptance=False,field_evidence=False,training=False,events=output,totals=totals))


if __name__=='__main__':
    p = argparse.ArgumentParser()
    for name in ('root','work','out'):
        p.add_argument(name,type=Path)
    p.add_argument('--results',required=True)
    a = p.parse_args()
    os.umask(0o077)
    print('ceiling',run(a.root.resolve(),a.work.resolve(),a.out.resolve(),a.results))

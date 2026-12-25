"""Evaluate first localized alerts, without trading away the pre-existing prompts."""
from collections import Counter,defaultdict
from pathlib import Path
import argparse
import math
import os

from scripts import fire_cite_window as clock, fire_secondary_score as previous
from scripts import fire_peak_rank as rank
from scripts import fire_secondary_history as past
from scripts.fire_stream_gaps import iou
from scripts.fire_semantic_inputs import require,store,digest

# Exposure-level comparisons. No threshold searches or training.
MODES = ('existing','geometry','semantic','three','four','new_area')
REQUIREMENTS = dict(three=.05, four=.05, strongest=.2, prior_seconds=120, prior_iou=.20,
                    minimum_local=0., acceptance=False, training=False, publish=False)


def choose(proposals,mode,previous_areas):
    require(mode in MODES,'Unknown policy')
    if mode=='existing':
        return None
    accepted = []
    for item in proposals:
        first,_,third,last = sorted(item['values'],reverse=True)
        local = item['local']
        require(type(local) is float and math.isfinite(local),'Invalid region score')
        if mode!='geometry' and local<REQUIREMENTS['minimum_local']:
            continue
        if mode in ('three','four','new_area') and third<REQUIREMENTS['three']:
            continue
        if mode in ('four','new_area') and (last<REQUIREMENTS['four'] or first<REQUIREMENTS['strongest']):
            continue
        if mode=='new_area' and (previous_areas is None or any(
                iou(item['box'],b)>=REQUIREMENTS['prior_iou'] for b in previous_areas)):
            continue
        priority = item['strength']*(1 if mode=='geometry' else 1+min(1.,local))
        accepted.append((priority,item))
    return max(accepted,key=lambda pair:pair[0])[1] if accepted else None


def preceding(cases,assignments):
    history = {}
    for entries in past.timeline(cases).values():
        for i,(stamp,key,_) in enumerate(entries):
            recent = [k for t,k,_ in entries[max(0,i-3):i] if 0<stamp-t<=REQUIREMENTS['prior_seconds']]
            history[key] = [a['box'] for k in recent for a in assignments.get(k,[])] if recent else None
    return history


def oracle(banks,refs):
    return {f'{n}x{top}':max((iou(box,r) for bank in banks[:n] for _,box in bank[:top]
                               for r in refs),default=0.)>=.5 for n in (1,2,4) for top in (1,3,5)}


def changes(out,pin,cases,areas,token):
    from scripts import fire_peak_delta as delta
    from scripts.fire_semantic_inputs import load
    index = load(out/'changes.json',token)
    data = delta.inputs(out,index['source'])
    scheme = delta.plan(cases,areas)
    require(data['current']==pin and data['history'].keys()==data['recent'].keys()==scheme.keys(),
            'Wrong history selection')
    scores = {}
    for n,checksum in index['blocks'].items():
        require(Path(n).name==n,'Invalid block')
        part = load(out/'change'/n,checksum)
        require(part['source']==index['source'] and part['device']==index['device']
                and scores.keys().isdisjoint(part['scores']),'Different or repeated history')
        scores.update(part['scores'])
    require(scores.keys()==data['requests'].keys(),'Missing prior scores')
    options = defaultdict(list)
    linked = set()
    for name,(_,stamp,items) in scheme.items():
        key,number = name.rsplit('/',1)
        candidate = areas[key][int(number)]
        refs = data['history'][name]
        expected = {name+'|'+origin:t for t,origin,_ in items}
        require(set(refs)<=expected.keys() and len(refs)==len(set(refs))
                and all(data['requests'][r]['crop']==candidate['box'] and 2<=stamp-expected[r]<=180 for r in refs),
                'Mismatched view, clock, or region')
        linked.update(refs)
        near = any(stamp-expected[r]<=delta.POLICY['nearest_seconds'] for r in refs)
        require(near==data['recent'][name],'Wrong recency')
        if near and delta.compare(candidate['local'],[scores[r] for r in refs]):
            options[key].append(candidate)
    require(linked==scores.keys(),'Unmatched history')
    return {key:choose(group,'geometry',[]) for key,group in options.items()}


def score(root,work,out,pin,change_pin=None):
    cases,jobs,banks,areas,seconds = rank.read(root,work,out,pin)
    prior = preceding(cases,areas)
    # Do not assign an arrival time or a history to unrelated hard negatives.
    chosen = {mode:{key:v for key,options in areas.items()
                    if (v:=choose(options,mode,prior.get(key))) is not None} for mode in MODES}
    if change_pin:
        chosen['rise'] = changes(out,pin,cases,areas,change_pin)
        chosen['supplement'] = {**chosen['rise'],**chosen['three']}
    results,limits,eligible = measure(root,cases,jobs,banks,areas,chosen,{'new_area','rise','supplement'})
    print('oracle',limits,'eligible',eligible)
    return store(out/('relative.json' if change_pin else 'results.json'),
                 dict(code=digest(Path(__file__).read_bytes()),scores=pin,changes=change_pin,
                 limits=limits,eligible=eligible,policies=REQUIREMENTS,results=results,
                 region_seconds=seconds,proposed=sum(map(len,areas.values())),calls=len(areas)))


def measure(root,cases,jobs,banks,areas,chosen,history_required):
    """Compare alternatives on identical cameras, first prompts, clocks and event ties."""
    from scripts import fire_peak_capture as cap
    tables = clock.opened(root/'首烟与连续值守实测-0130/人工核验')
    refs = clock.annotations(root/'同机位连续观测与火场时延-0213/端点标注',tables)
    first = clock.verified_json(root/'固定机位位移与烟雾时序-0207/早期对比/expert-summary.json',clock.FIRST)
    joins = clock.verified_json(root/'火场反查与同刻前序-0204/joins.json',clock.JOINS)
    require(not chosen['existing'] and all(picks.keys()<=areas.keys() for picks in chosen.values()),
            'Unplanned camera exposure or changed baseline')
    for name,rows in cases.items():
        for i,row in enumerate(rows):
            require((f'{name}/{i}' in areas)==cap.enabled(row),'Eligibility drift')
    limits = Counter()
    eligible = Counter()
    results = {}
    for mode,picks in chosen.items():
        clear = Counter()
        matched = defaultdict(list)
        scores = {}
        for k,(item,photos,votes,_) in tables.items():
            name = 'camera/'+k
            rows = cases[name]
            flags = []
            for i,(r,p,v) in enumerate(zip(rows,photos,votes,strict=True)):
                key = f'{name}/{i}'
                require(r['stamp']==item['frames'][i]['epoch'] and r['primary']==v['yolo11n']['score']
                        and r['secondary']==v['temporal']['secondary'] and r['temporal'] is v['temporal']['response']
                        and (key not in jobs or jobs[key][3]['sha']==p['sha256']),'Different camera record')
                picked = picks.get(key)
                flags.append((picked['box'] if picked else None,{mode:bool(picked)}))
            if item['role']=='no_smoke':
                clear.update(previous.timing([r['stamp'] for r in rows],
                            [r['temporal'] or f[1][mode] for r,f in zip(rows,flags,strict=True)]))
                continue
            snapshot = first['results'][k]['first_boxes']
            current,measures = previous.view(rows,flags,mode,item,votes,refs[k],snapshot)
            at, = [i for i,r in enumerate(rows) if r['onset']==0]
            key = f'{name}/{at}'
            require(rows[at]['stamp']==item['human']['R'],'Wrong onset')
            if mode=='existing' and refs[k]['R']:
                limits.update(oracle(banks[key],refs[k]['R']))
                if key in areas:
                    eligible['photos']+=1
                    eligible.update(oracle(banks[key],refs[k]['R']))
                    eligible['clustered']+=int(any(iou(opt['box'],ref)>=.5
                                        for opt in areas[key] for ref in refs[k]['R']))
            measures.update(train=item['split']=='train',timely_val=measures['short'] and item['split']=='val',
                            aligned_val=measures['aligned'] and item['split']=='val',
                            lower_rank=measures['added'] and measures['aligned'] and
                                not any(s==1 for s in picks[key]['rank']))
            scores[k] = measures
            identity = joins['views'].get(item['name'],{}).get('id')
            if identity:
                matched[identity].append(current)
        require(len(scores)==109 and matched.keys()==joins['registries'].keys()
                and sum(map(len,matched.values()))==45,'Wrong linked events')
        events = {k:clock.incident(v,'temporal') for k,v in matched.items()}
        totals = {k:sum(v[k] for v in scores.values()) for k in next(iter(scores.values()))}
        metrics = {k:sum(v[k] for v in events.values()) for k,a in next(iter(events.values())).items()
                   if type(a) is bool}
        days = sorted((r['stamp'],r['primary']>=.5 or f'{k}/{i}' in picks)
                      for k,rs in cases.items() if k.startswith('days/') for i,r in enumerate(rs))
        require(len(days)==2880 and all(0<b[0]-a[0]<=90 for a,b in zip(days,days[1:])),
                'Missing day history')
        burden = previous.timing([v[0] for v in days],[v[1] for v in days])
        hard = None if mode in history_required else sum(
            r['primary']>=.5 or f'hard/clear/{i}' in picks for i,r in enumerate(cases['hard/clear']))
        results[mode] = dict(views=scores,summary=totals,events=events,linked=metrics,
                             clear=dict(clear),days=burden,hard=hard,extra=picks)
        print(mode,*[totals[k] for k in ('response','aligned','clean','short','consistent','early')],
              metrics['common_located'],metrics['common_premature'],metrics['no_known_dispute'],
              clear['triggers'],clear['consecutive'],burden['triggers'],burden['consecutive'],hard,flush=True)
    base = results['existing']
    require(base['summary']['annotated']==102 and base['summary']['short_label']==50
            and base['summary']['aligned']==26 and base['summary']['short']==9
            and base['linked']['common']==21 and base['linked']['common_located']==4
            and base['clear']['triggers']==43 and base['days']['triggers']==63 and base['hard']==8,
            'Baseline replay changed')
    for data in results.values():
        require(all(not old['response'] or data['views'][k]['response'] for k,old in base['views'].items()),
                'An existing response was lost')
    return results,dict(limits),dict(eligible)


if __name__=='__main__':
    p = argparse.ArgumentParser()
    for name in ('root','work','out'):
        p.add_argument(name,type=Path)
    p.add_argument('--scores',required=True)
    p.add_argument('--changes')
    a = p.parse_args()
    os.umask(0o077)
    print('result',score(a.root.resolve(),a.work.resolve(),a.out.resolve(),a.scores,a.changes))

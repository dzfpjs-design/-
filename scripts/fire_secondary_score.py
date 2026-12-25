"""Replay auxiliary-only regions without changing the first response, reveal clock or UI."""
import argparse
from collections import Counter,defaultdict
import math
import os
from pathlib import Path

from generic_agents.smoke_detector import _broad
from scripts import fire_secondary_capture as capture, fire_secondary_regions as regions
from scripts import fire_semantic_score as bench, fire_cite_window as clock
from scripts.fire_semantic_inputs import digest, require, store

MODES = ('existing','all','local','local_narrow')


def modes(value,box):
    require(type(value) is float and math.isfinite(value),'Invalid model result')
    require(capture._box(box) is not None,'Invalid auxiliary box')
    passed = value>capture.RULES['cutoff']
    return dict(existing=False,all=True,local=passed,local_narrow=passed and not _broad(box))


def paired(name,rows,manifest,values,history=None):
    require(manifest['inventory'][name]==len(rows),'Changed sequence')
    choices = []
    for i,r in enumerate(rows):
        k = f'{name}/{i}'
        if capture.qualifies(r):
            item = manifest['frames'][k]
            box = item['crop']
            if name.startswith('video/'):
                require(item['sha']==r['jpeg'] and box==r['secondary_box'],'Changed video candidate')
            options = modes(values[k],box)
            if history is not None and options['local_narrow'] and name.startswith(('camera/','days/')):
                require(k in history and type(history[k]) is bool,'Missing background decision')
                options['local_narrow'] = history[k]
            choices.append((box,options))
        else:
            require(k not in values,'Unexpected candidate')
            choices.append((None,dict.fromkeys(MODES,False)))
    return choices


def timing(times,flags):
    stable = clock.cite.negative(times,flags,warmup=clock.WARM)
    full = clock.cite.negative(times,flags,warmup=0)
    hits = full['triggers']
    return dict(frames=len(times),triggers=len(hits),active=int(bool(hits)),
                consecutive=len(full['episodes']), after_warmup=len(stable['episodes']),
                paired_seconds=stable['paired_s'], available=full['paired_s'],
                five_minutes=int(bool(hits))+sum(b-a>300 for a,b in zip(hits,hits[1:])))


def view(rows,choices,mode,item,values,refs,frozen):
    at, = [i for i,r in enumerate(rows) if r['onset']==0]
    original = [clock.cite.decisions(v,.5) for v in values]
    times = [r['stamp'] for r in rows]
    require([v['temporal'] for v in original]==[r['temporal'] for r in rows],
            'Temporal history changed')
    votes = [dict(v,temporal=v['temporal'] or add[mode])
             for v,(_,add) in zip(original,choices,strict=True)]
    extra = not original[at]['temporal'] and votes[at]['temporal']
    regions_at_r = dict(frozen)
    if extra:
        regions_at_r['temporal'] = [True,choices[at][0]]
    current = clock.camera(times,votes,item['human'],refs,regions_at_r)
    candidate = current['methods']['temporal']
    early = candidate['prior'] or (candidate['first'] is not None and candidate['first']<current['R'])
    good = bool(candidate['aligned'] and not early)
    short = current['R']-current['L']<=60
    measures = dict(response=candidate['trigger'],added=extra,early=early,aligned=candidate['aligned'],
                    clean=good,short=good and short,consistent=good and short and not current['left_box'],
                    annotated=current['right_box'],short_label=current['right_box'] and short,
                    consistent_label=current['right_box'] and short and not current['left_box'])
    return current,measures


def cameras(root,cases,manifest,values,history=None):
    raw = root/'首烟与连续值守实测-0130/人工核验'
    tables = clock.opened(raw)
    refs = clock.annotations(root/'同机位连续观测与火场时延-0213/端点标注',tables)
    first = clock.verified_json(root/'固定机位位移与烟雾时序-0207/早期对比/expert-summary.json',clock.FIRST)
    linked = clock.verified_json(root/'火场反查与同刻前序-0204/joins.json',clock.JOINS)
    data = {}
    for mode in MODES:
        matched,clear,rows = defaultdict(list),Counter(),{}
        for k,(record,photos,votes,_) in tables.items():
            key = 'camera/'+k
            frames = cases[key]
            choices = paired(key,frames,manifest,values,history)
            for i,(r,p,v) in enumerate(zip(frames,photos,votes,strict=True)):
                require(r['stamp']==record['frames'][i]['epoch'] and r['primary']==v['yolo11n']['score']
                        and r['secondary']==v['temporal']['secondary']
                        and r['temporal'] is v['temporal']['response'],'Stale camera history')
                if choices[i][0]:
                    require(p['sha256']==manifest['frames'][f'{key}/{i}']['sha'],'Different exposure')
            if record['role']=='no_smoke':
                clear.update(timing([r['stamp'] for r in frames],
                                    [r['temporal'] or c[mode] for r,(_,c) in zip(frames,choices,strict=True)]))
                continue
            old = first['results'][k]['first_boxes']
            result,rows[k] = view(frames,choices,mode,record,votes,refs[k],old)
            identity = linked['views'].get(record['name'],{}).get('id')
            if identity:
                matched[identity].append(result)
        require(len(rows)==109 and matched.keys()==linked['registries'].keys() and len(matched)==29
                and sum(map(len,matched.values()))==45,'Incomplete cohort')
        events = [clock.incident(group,'temporal') for group in matched.values()]
        data[mode] = dict(clear=dict(clear),views=rows,
            total={m:sum(v[m] for v in rows.values()) for m in next(iter(rows.values()))},
            events={m:sum(v[m] for v in events) for m,x in events[0].items() if type(x) is bool})
    return data


def controls(cases,manifest,values,history=None):
    days,hard = [],[]
    for name,rows in cases.items():
        if not name.startswith(('days/','hard/')):
            continue
        buffer = days if name.startswith('days/') else hard
        buffer.extend(zip(rows,paired(name,rows,manifest,values,history),strict=True))
    days.sort(key=lambda e:e[0]['stamp'])
    stamps = [r['stamp'] for r,_ in days]
    require(len(hard)==66 and len(stamps)==2880 and all(0<b-a<=90 for a,b in zip(stamps,stamps[1:])),
            'Wrong control split or discontinuous camera days')
    return {mode:dict(days=timing(stamps,[r['primary']>=.5 or c[mode] for r,(_,c) in days]),
                      hard=sum(r['primary']>=.5 or c[mode] for r,(_,c) in hard)) for mode in MODES}


def video_summary(rows,choices,unit):
    from scripts.fire_wire_compare import offsets
    from generic_agents.fire_watch_focus import auxiliary
    times = [r['pts'] for r in rows]
    # A photo eligible for the current focus overlay does not count as a new region.
    # Actual retention also depends on image quality, batch choice, limits and operator state.
    totals = {}
    for m in MODES[1:]:
        hits = [c[m] for _,c in choices]
        compact = sum(hit and auxiliary(r['secondary'],r['secondary_box'],.5) is not None
                      for hit,r in zip(hits,rows,strict=True))
        arm = Counter(frames=len(rows),eligible=sum(hits),small=compact,clips=int(any(hits)))
        for indices in offsets(times,unit):
            arm['phases'] += 1
            arm['active'] += int(any(hits[i] for i in indices))
            if len(indices)<5:
                continue
            arm['first_five'] += 1
            if any(rows[i]['primary']>=.5 for i in indices[:5]):
                continue
            if any(hits[i] for i in indices[:5]):
                arm['first_supplement'] += 1
        totals[m] = dict(arm)
    return totals


def run(root,work,out,seal):
    manifest,_,_,cases,_ = regions.inputs(root,work,out)
    values,seconds = regions.results(out,manifest,seal)
    camera = cameras(root,cases,manifest,values)
    contrasts = controls(cases,manifest,values)
    clips,totals = {},defaultdict(Counter)
    for label,rows,unit in capture.videos(root):
        choices = paired('video/'+label,rows,manifest,values)
        clips[label] = video_summary(rows,choices,unit)
        for m,summary in clips[label].items():
            totals[label.split('/')[1]+'/'+label[:3]+'/'+m].update(summary)
    require(values.keys()==manifest['frames'].keys() and len(clips)==44,'Incomplete exposure set')
    package = dict(code=digest(Path(__file__).read_bytes()),index=seal,seconds=seconds,camera=camera,
                   controls=contrasts,clips=clips,video={k:dict(v) for k,v in totals.items()},
                   exposures=len(values),policy=capture.RULES,new_eligible=0)
    print('scored',store(out/'comparison.json',package))


if __name__=='__main__':
    parser = argparse.ArgumentParser()
    for name in ('root','work','out'):
        parser.add_argument(name,type=Path)
    parser.add_argument('--seal',required=True)
    args = parser.parse_args()
    os.umask(0o077)
    run(args.root.resolve(),args.work.resolve(),args.out.resolve(),args.seal)

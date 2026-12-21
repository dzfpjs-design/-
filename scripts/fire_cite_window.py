"""First-alert evidence on fixed, previously opened camera clocks. No training or release."""
from collections import Counter, defaultdict
from itertools import pairwise
import os
from pathlib import Path
import sys

from scripts import fire_cite_score as cite
from scripts import fire_tube_boxes as boxes
from scripts.fire_cite_archive import check
from scripts.fire_cite_localize import annotation
from scripts.fire_occurrence_source import digest, publish, verified_json
from scripts.fire_stream_gaps import iou

METHODS = ('yolo11n','yolov8s','temporal','smokeynet')
CAMERA = 'f474a6d3b089d52b6f22dd206a8e63fbc2d464715e621b046fc499c9497fe326'
JOINS = 'f2d1bb8cf0a1d05fce0b8753752cae246fe719d70250a60d5a99990ac7d815af'
FIRST = 'e23f433f29ef20c34bebdc564a60d585e890ec08e3c465b188e4ae5e60264d6f'
SPATIAL = '99c7ba5f029883571f2f400ecd7d46236309312ce51815e1718f71975934ae10'
OFFLINE = dict(acceptance=False, field_evidence=False, training=False, publish_model=False)


def opened(raw):
    from scripts import fire_shift_packets as packets
    verified = verified_json(raw/'comparison.json', boxes.LEGACY)
    tables = packets.corpus(raw)
    retained = {r['key']:r for r in verified['records']
                if r['split'] in ('train','val') and r['retained']}
    check(Counter(v['role'] for v in retained.values())=={'onset':109,'no_smoke':10},
          'Development cohort changed')
    result = {}
    for k,old in retained.items():
        record,images,values = tables[k]
        check(all(record[f]==old[f] for f in ('camera','name','split','human','role')),
              'Camera identity or label changed')
        result[k] = record,images,values,old
    return result


def targets(tables):
    """Freeze annotation membership on the two human endpoints before reading any votes."""
    selected = {}
    for k,(record,images,_,_) in tables.items():
        if record['role']!='onset':
            continue
        pair = record['human']
        for f,im in zip(record['frames'],images,strict=True):
            if f['epoch'] not in (pair['L'],pair['R']):
                continue
            p = Path(f['frame']).with_suffix('.txt')
            name = 'pyronear2025/data/'+str(p.parent/'labels'/p.name)
            check(not p.is_absolute() and '..' not in p.parts and p.parts[0] in ('train','val')
                  and name not in selected,'Unexpected pair')
            selected[name] = dict(key=k, at=f['epoch'], image=im['sha256'],
                                  side='L' if f['epoch']==pair['L'] else 'R')
    check(len(selected)==218,'Incomplete camera pairs')
    return selected


def acquire(root, out):
    from scripts import fire_shift_locations as places
    raw = root/'首烟与连续值守实测-0130/人工核验'
    places.acquire(raw, out/'端点标注', targets(opened(raw)))

LABELS = '3b3c365e861a088a3f15cce02b5c63cc980b70199c28a13589773dd04dbf90a8'
WARM = cite.replay.PLAN['negative_warmup_frames']
GAP = cite.replay.PLAN['maximum_gap']


def annotations(folder,tables):
    index = verified_json(folder/'locations.json',LABELS)
    plan = verified_json(folder/'location-plan.json',index['plan'])
    check(plan['targets']==targets(tables) and plan['available']==sorted(index['entries']),
          'Changed first-visible links')
    pairs = defaultdict(dict)
    for name,t in plan['targets'].items():
        refs = []
        if name in index['entries']:
            path = folder/(digest(name.encode())+'.txt')
            check(path.resolve()==path.absolute(),'Linked annotation')
            data = path.read_bytes()
            check(digest(data)==index['entries'][name],'Changed annotation')
            refs = [annotation(row) for row in data.splitlines() if row.strip()]
            check(refs,'Expected a labelled region')
        pairs[t['key']][t['side']] = refs
    return pairs


def camera(times,votes,human,refs,regions):
    """Warm-up affects completeness only. It cannot erase a prompt, nor reset the deadline."""
    begin,end,left,right = (human[k] for k in ('group_first','group_last','L','R'))
    check(times==sorted(set(times)) and begin<=left<right<=end and
          {begin,end,left,right}<=set(times) and len(times)==len(votes),'Inconsistent interval')
    lo,hi = times.index(begin),times.index(end)+1
    group = times[lo:hi]
    check(all(b-a<=GAP for a,b in pairwise(group)) and
          (not lo or begin-times[lo-1]>GAP) and (hi==len(times) or times[hi]-end>GAP),
          'Inconsistent continuity group')
    warm = group[WARM] if len(group)>WARM else None
    contaminated = cite.cross_gap(times,human)
    ready = not contaminated and warm is not None and warm<=left
    out = {}
    for key in METHODS:
        flags = [row[key] for row in votes]
        check(all(v is None or type(v) is bool for v in flags),'Invalid vote')
        pairs = list(zip(group,flags[lo:hi],strict=True))
        first = next((t for t,v in pairs if v),None)
        # Earlier groups can neither qualify nor silently cancel a premature alert.
        prior = any(flags[:lo])
        missing = sum(v is None for t,v in pairs[WARM:] if t<=right)
        at_r = flags[times.index(right)]
        signal,roi = regions[key]
        check(signal is at_r and bool(signal)==bool(roi),'Region does not match decision')
        overlap = max((iou(roi,ref) for ref in refs['R']),default=None) if roi else None
        # A broad tile can cover the reference centre without locating the smoke.
        covers = bool(roi) and any(roi[0]<=(a+c)/2<=roi[2] and roi[1]<=(b+d)/2<=roi[3]
                                   for a,b,c,d in refs['R'])
        out[key] = dict(first=first,prior=prior,missing=missing,
            complete=ready and missing==0, evaluated=at_r is not None,trigger=at_r,
            before_warm=first is not None and (warm is None or first<warm),
            after_group=any(flags[hi:]),iou=overlap,covers=covers,
            aligned=overlap is not None and overlap>=.5)
    return dict(L=left,R=right,first_epoch=begin,last_epoch=end,warm=warm,
                enough_history=ready,prior_in_range=contaminated,
                left_box=bool(refs['L']),right_box=bool(refs['R']),methods=out)


def incident(views,key):
    """Judge the very first prompt, including ties. Never replace a bad first alert."""
    left,right = min(v['L'] for v in views),min(v['R'] for v in views)
    by_method = [v['methods'][key] for v in views]
    first = min((v['first'] for v in by_method if v['first'] is not None),default=None)
    opened = [v for v in views if first is not None and v['methods'][key]['first']==first]
    complete = all(v['complete'] for v in by_method)
    common = all(p['complete'] for v in views for p in v['methods'].values())
    premature = any(first<v['R'] for v in opened)
    previous = any(p['prior'] for p in by_method)
    in_time = bool(opened) and not premature and not previous and first<=left+60
    # We have fresh reference boxes only at R. A later positive frame is unverified.
    exact = bool(opened) and all(first==v['R'] and v['right_box'] for v in opened)
    same_place = exact and all(v['methods'][key]['aligned'] for v in opened)
    disputed = any(v['left_box'] for v in views)
    lag = dict(from_last_clear=first-left,from_first_smoke=first-right) if opened else None
    return dict(first=first,views=len(views),prior_prompt=previous,premature=premature,
                lag_s=lag,common_premature=common and premature,
                during_warmup=any(p['before_warm'] for p in by_method),
                ready=complete,common=common,interval_le_60=right-left<=60,
                common_short=common and right-left<=60,
                conflict=disputed, examined_first_location=exact,
                timed=complete and in_time,common_timed=common and in_time,
                common_timed_with_box=common and in_time and exact,
                common_timed_center=common and in_time and exact and
                    all(v['methods'][key]['covers'] for v in opened),
                common_located=common and in_time and same_place,
                no_known_dispute=common and in_time and same_place and not disputed)


def controls(times,votes):
    """Require alerts on identical available exposures when comparing nuisance prompts."""
    common = [all(v[k] is not None for k in METHODS) for v in votes]
    out = {}
    for key in METHODS:
        flags = [v[key] for v in votes]
        shared = [v if keep else None for v,keep in zip(flags,common,strict=True)]
        full = cite.negative(times,flags,warmup=WARM)
        same = cite.negative(times,shared,warmup=WARM)
        out[key] = dict(all_prompts=sum(v is True for v in flags),
                        raw=len(full['triggers']),raw_episodes=len(full['episodes']),
                        paired_s=same['paired_s'],missing=same['unavailable'],
                        prompts=len(same['triggers']),episodes=len(same['episodes']))
    return out


def totals(rows):
    rows = list(rows)
    return {m:{k:sum(item[m][k] for item in rows)
               for k,v in rows[0][m].items() if type(v) is bool} for m in METHODS}


def run(root,out):
    from scripts import fire_shift_packets as packets
    packets.private(out)
    raw = root/'首烟与连续值守实测-0130/人工核验'
    linked = root/'火场反查与同刻前序-0204'
    base = root/'固定机位位移与烟雾时序-0207'
    joins = verified_json(linked/'joins.json',JOINS)
    baseline = verified_json(linked/'camera.json',CAMERA)
    spatial = verified_json(base/'烟羽位置/location-summary.json',SPATIAL)
    evidence = verified_json(base/'早期对比/expert-summary.json',FIRST)['results']
    references = {v['key']:v for v in spatial['rows'] if v['first'] and v['retained']}
    tables = opened(raw)
    refs = annotations(out/'端点标注',tables)
    check(baseline['joins']==JOINS and baseline['source']==boxes.LEGACY and
          evidence.keys()==tables.keys() and baseline['views'].keys()==references.keys()==refs.keys(),
          'Incomplete first-alert data')
    cameras,smoke,clear,events = set(),{}, {},defaultdict(list)
    for k,(record,images,values,old) in tables.items():
        times = [f['epoch'] for f in record['frames']]
        for im in images:
            boxes.read(raw,dict(file=im['file'],sha=im['sha256']))
        votes = [cite.decisions(row,.5) for row in values]
        human,station = record['human'],record['camera'].casefold()
        check(evidence[k]['role']==record['role'] and evidence[k]['split']==record['split'],
              'Changed replay subset')
        if record['role']=='no_smoke':
            check(all(cite.negative(times,[v[m] for v in votes])==old['methods'][m] for m in METHODS),
                  'Control changed')
            clear[k] = dict(camera=station,methods=controls(times,votes))
            continue
        check(all(cite.onset(times,[v[m] for v in votes],human)==old['methods'][m] for m in METHODS),
              'Onset changed')
        at = times.index(human['R'])
        frozen = evidence[k]['first_boxes']
        check(references[k]['references']==refs[k]['R'] and references[k]['time']==times[at] and
              all(frozen[m][1]==(values[at][m] or {}).get('box') for m in ('temporal','yolo11n','smokeynet')),
              'Different first exposure')
        result = camera(times,votes,human,refs[k],frozen)
        identity = joins['views'].get(record['name'],{}).get('id')
        check(identity==baseline['views'][k]['event'] and
              all(next((t for t,v in zip(times,votes,strict=True) if v[m]),None)==baseline['views'][k]['first'][m]
                  for m in METHODS),'First-alert history changed')
        smoke[k] = dict(result,camera=station,identity=identity)
        if identity:
            cameras.add(station)
            events[identity].append(result)
    check(events.keys()==joins['registries'].keys() and len(events)==29 and
          sum(map(len,events.values()))==45,'Missing registered event')
    event_rows = {uid:{m:incident(group,m) for m in METHODS} for uid,group in events.items()}
    panel = {k:{m:incident([v],m) for m in METHODS} for k,v in smoke.items()}
    matched = [k for k,v in clear.items() if v['camera'] in cameras]
    burden = {}
    for name,subset in [('controls',list(clear)),('same_station',matched)]:
        metrics = next(iter(clear.values()))['methods']
        by_method = {m:{field:sum(clear[k]['methods'][m][field] for k in subset)
                        for field in metrics[m]} for m in METHODS}
        burden[name] = dict(count=len(subset),by_method=by_method)
    summary = dict(by_event=totals(event_rows.values()),by_view=totals(panel.values()),**burden)
    result = dict(summary=summary,events=event_rows,views=smoke,controls=clear,matched=matched,
                  clock=cite.CLOCK,replay=cite.RUN,previous=CAMERA,labels=LABELS,
                  regions=SPATIAL,first_boxes=FIRST,registry=JOINS,
                  history_frames=WARM,gap_s=GAP,**OFFLINE)
    publish(out/'first-alert.json',result)
    print('29 groups, 109 onset views, 10 controls, matched',len(matched),digest((out/'first-alert.json').read_bytes()))


if __name__=='__main__':
    os.umask(0o077)
    if sys.argv[3:]==['--labels']:
        acquire(Path(sys.argv[1]),Path(sys.argv[2]))
    else:
        check(len(sys.argv)==3,'Unexpected arguments')
        run(Path(sys.argv[1]),Path(sys.argv[2]))

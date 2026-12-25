"""Local paired smoke training. No validation, timeline or blind imagery enters the training pool."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from collections import defaultdict
from datetime import datetime,timezone
from pathlib import Path
import os

from generic_agents.smoke_sequence import _box
from scripts import fire_semantic_local as local,fire_secondary_regions as frozen
from scripts.fire_semantic_inputs import digest,load,require,store

CURRENT = '507c16a51d150f86c5b4f36344d9e6a60b9573e639029acfdf4dcfcdb5d0fbad'
EARLIER = '5a9ec190a4a34fd6aa89331c959160f8a6b6fe8d863085bf7b68df6c309d87ac'
SCORES = 'c9db98fcfdb1582cb5d1a08623932eb018e4d56218a5fc5d604a7f642fc4849a'
PRIOR_SCORES = 'a8c127f77c849a866a25e89cfd4cca716986ce7d6e4cbd4d6763ef7d37a802a2'
SOURCE = '74bd084f815471db1e057b9235868ccd44e5b18f45a4c7ef14d5261bf11404b1'
RULE = dict(exclude_days=3,earliest=0,latest=180,maximum_edge=.15,
            background=[-600,-1800],min_gap=60,max_gap=180,
            release=False,field_evidence=False,blind_evaluation=False)


def station(name):
    # Both _FIRE- and _FIRE_ delimit the same source station.
    from scripts.fire_pair_data import station as source_station
    return source_station(name.replace('_FIRE-','_FIRE_',1))


def reserve(records,links):
    """All stations seeing the same event or sharing the archive date are held out together."""
    dates,events = defaultdict(set),defaultdict(set)
    for day,station,event in records.values():
        dates[day].add(station)
        if event:
            events[event].add(station)
    require(set(events)==set(links),'Unmapped incident')
    return {k:sorted(dates[day]|events.get(event,set())) for k,(day,_,event) in records.items()}


def retained(rows,days):
    grouped = defaultdict(list)
    for row in rows:
        require(row['split']=='train' and row['event']==row['group'][:8],'Unexpected training origin')
        day = datetime.strptime(row['event'],'%Y%m%d').date().toordinal()
        if row['target'] and all(abs(day-d)>RULE['exclude_days'] for d in days):
            grouped[row['group']].append(row)
    return grouped


def picture(item,box):
    return dict(file='样本库/'+item['file'],sha=item['digest'],crop=box)


def triples(root,groups):
    """An annotated early plume and two older, empty-annotation frames in the same view."""
    from generic_agents.smoke_fixed_view import camera_view,same_background
    from generic_agents.smoke_detector import _decode
    from generic_agents.smoke_sequence import SmokeFrame
    import cv2
    cv2.setNumThreads(1)
    pairs = []
    for group,series in sorted(groups.items()):
        views = {}
        require(len({r['site'] for r in series})==1 and len({r['stamp']-r['t'] for r in series})==1,
                'Ambiguous source clock or station')
        def sight(v):
            key = v['digest']
            if key not in views:
                frame = SmokeFrame('research',group,group,key,datetime.fromtimestamp(v['stamp'],timezone.utc),0.)
                views[key] = camera_view(frame,_decode(local.read(root,root,picture(v,None))))
            return views[key]
        series = sorted(series,key=lambda v:v['stamp'])
        left = [v for v in reversed(series) if not v['box'] and RULE['background'][1]<=v['t']<=RULE['background'][0]]
        for pos in series:
            if not (pos['box'] and RULE['earliest']<=pos['t']<=RULE['latest']):
                continue
            a,b,c,d = _box(pos['box'])
            if max(c-a,d-b)>RULE['maximum_edge']:
                continue
            options = [(n,m) for n in left for m in left if RULE['min_gap']<=n['stamp']-m['stamp']<=RULE['max_gap']]
            for n,m in options:
                if (not all(same_background(sight(i),sight(j)) for i,j in ((pos,n),(pos,m),(n,m)))
                        or len({sight(v).pixels_sha256 for v in (pos,n,m)})!=3):
                    continue
                pairs.append(dict(group=group,event=pos['event'],site=pos['site'],elapsed=pos['t'],
                       stamps=[v['stamp'] for v in (pos,n,m)],frames=[picture(v,pos['box']) for v in (pos,n,m)]))
                break
    return pairs


def inventory(root,work,previous,peaks):
    from scripts import fire_cite_window as clock
    from scripts import fire_pair_data
    from scripts import fire_peak_rank as rank
    from scripts import fire_peak_delta as delta
    tables = clock.opened(root/'首烟与连续值守实测-0130/人工核验')
    linked = clock.verified_json(root/'火场反查与同刻前序-0204/joins.json',clock.JOINS)
    records = {}
    for k,(rec,_,_,_) in tables.items():
        name = rec['name']
        site = rec['camera'].split('-')[0].lower()
        require(site==station(name),'Station name mismatch')
        records['camera/'+k] = (fire_pair_data.date(name),site,linked['views'].get(name,{}).get('id'))
    blocked = reserve(records,linked['registries'])
    _,_,base,cases,requests = frozen.inputs(root,work,previous)
    # The two watch days come from Boucher Hill. French negatives use the earlier site split.
    blocked.update({k:['bh'] for k in cases if k.startswith('days/')})
    blocked['hard/clear'] = []
    manifest = load(peaks/'areas.json',CURRENT)
    earlier = delta.inputs(peaks,EARLIER)
    require(manifest['task']==rank.identify() and earlier['current']==SCORES
            and load(peaks/'changes.json',PRIOR_SCORES)['source']==EARLIER,'Unexpected replay')
    require({key.rsplit('/',1)[0] for key in manifest['assignments']}<=blocked.keys(),'Missing station')
    days = sorted({day for day,_,_ in records.values()})
    raw = load(root/'烟羽专用训练/history/train.json',SOURCE)
    groups = retained(raw,days)
    for group,rows in groups.items():
        require(all(v['site']==station(group) for v in rows),'Wrong training site')
    training = triples(root,groups)
    require(training and all(any(t['site'] not in b for t in training) for b in blocked.values()),
            'No training sites after exclusion')
    images = {v['sha'] for row in training for v in row['frames']}
    eval_digests = {p['sha256'] for _,photos,_,_ in tables.values() for p in photos}
    for collection in (manifest['frames'],earlier['requests']):
        eval_digests.update(v['sha'] for v in collection.values())
    require(images.isdisjoint(eval_digests) and images.isdisjoint(v['sha'] for v in base),
            'A training photo has been reused')
    # Exclude a complete triple even if only its older background has a
    # near-duplicate. Do this before looking at predictions or locations.
    photos = {v['sha']:v for row in training for v in row['frames']}
    evaluation = {requests[r['id']]['sha']:requests[r['id']] for k,rows in cases.items()
                  if k in blocked for r in rows}
    for source in (manifest['frames'],earlier['requests']):
        evaluation.update({v['sha']:v for v in source.values()})
    with ThreadPoolExecutor(6) as pool:
        rejected = local.distinct(root,root,peaks/'proposals',photos.values(),evaluation,pool)
    eligible = [row for row in training if not any(v['sha'] in rejected for v in row['frames'])]
    require(eligible and all(any(t['site'] not in b for t in eligible) for b in blocked.values()),
            'No disjoint examples left for a station')
    print('screened',len(evaluation),'excluded',len(training)-len(eligible),flush=True)
    return dict(source=SOURCE,rule=RULE,code=digest(Path(__file__).read_bytes()),days=days,
                blocked=blocked,triples=eligible,excluded=sorted(rejected),seed=frozen.capture.TRANSFER,
                regions=CURRENT,history=EARLIER,predictions=SCORES,prior=PRIOR_SCORES)


if __name__=='__main__':
    p = argparse.ArgumentParser()
    for name in ('root','work','previous','peaks','out'):
        p.add_argument(name,type=Path)
    a = p.parse_args()
    os.umask(0o077)
    data = inventory(a.root.resolve(),a.work.resolve(),a.previous.resolve(),a.peaks.resolve())
    print('triples',len(data['triples']),'sites',len({r['site'] for r in data['triples']}),
          'dates',len({r['event'] for r in data['triples']}),'plan',store(a.out/'train-plan.json',data))

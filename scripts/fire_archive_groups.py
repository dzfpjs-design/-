"""Merge two sealed HPWREN/WFIGS research archives. No image display, model or network."""
import argparse
from collections import Counter
from datetime import datetime
from itertools import combinations
import json
import math
from pathlib import Path

from scripts.fire_archive_clips import CLIPS, LINKS, VIDEOS, chronology, read, require, verify
from scripts.fire_feature_maps import seal

SUPPLEMENT = '895b65be782e007d6553be3cdd1db9bbfd9add116e0fc9f93270fa90f640b7ab'
MOVIES = 'c0d529576a03d51da6d49dc785483e87397751633cfdf39e222707cdd61b9337'


def distance(a,b):
    first,second = math.radians(a['lat']),math.radians(b['lat'])
    delta = math.radians(a['lon']-b['lon'])
    r = math.sin((first-second)/2)**2 + math.cos(first)*math.cos(second)*math.sin(delta/2)**2
    return 12742*math.asin(min(1,math.sqrt(r)))


# Same Californian source snapshots used to choose the archives. Geometry is
# a review cue only. No image content or model response can change the groups.
REGISTRY = ('56726ab0a1b6119d30435002ffee802b73414dde928904e8281f74f0be9b6973',
            'c370dae21d5fac143564a0c287fb38f8b5426931ad0850af9ddf25237fb4731a',
            '6f07c6302d626ef1983756d50f2859e306b90b2b66fcdfac65a7f03d14a50abe')


def registry(first,second):
    features = json.loads(read(first/'events.json',REGISTRY[0]))['response']['features']
    features += json.loads(read(first/'extra.json',REGISTRY[1]))
    features += json.loads(read(second/'late.json',REGISTRY[2]))['features']
    records = {}
    for feature in features:
        item = feature['attributes']
        key = item['IrwinID']
        require(key and key not in records and item['IncidentTypeCategory']=='WF'
                and item['IsValid']==1 and not item['CpxID'])
        records[key] = item
    require(len(records)==1700)
    return records


def bearing(a,b):
    x,y = math.radians(a['lat']),math.radians(b['lat'])
    delta = math.radians(b['lon']-a['lon'])
    return math.degrees(math.atan2(math.sin(delta)*math.cos(y),
                                  math.cos(x)*math.sin(y)-math.sin(x)*math.cos(y)*math.cos(delta)))%360


def context(event,times,records):
    camera = dict(lat=event['station_lat'],lon=event['station_lon'])
    key,t = event['irwin'],event['reported']
    source = records[key]
    require(source['UniqueFireIdentifier']==event['official_id'] and
            source['FireDiscoveryDateTime']//1000==t and
            (source['InitialLatitude'],source['InitialLongitude'])==(event['lat'],event['lon']))
    require(abs(distance(camera,event)-event['distance_km'])<0.02 and
            abs(bearing(camera,event)-event['bearing'])<0.01)
    # The interval is relative to the registry, never a label for first smoke.
    gaps = [b-a for a,b in zip(times,times[1:]) if b>t-600 and a<t+600]
    require(times[0]<=t-600 and times[-1]>=t+600 and min(gaps)>0)
    hits,unplaced = [],[]
    for other,row in records.items():
        start = row['FireDiscoveryDateTime']/1000
        if other==key or not times[0]-86400<=start<=times[-1]:
            continue
        end = row.get('FireOutDateTime')
        if end and start<=end/1000<times[0]:
            continue
        # California records contain nulls and a zero longitude.
        if not row['InitialLatitude'] or not row['InitialLongitude']:
            if start>=times[0]:
                unplaced.append(other)
            continue
        loc = dict(lat=row['InitialLatitude'],lon=row['InitialLongitude'])
        km = distance(camera,loc)
        offset = abs((bearing(camera,loc)-event['center_deg']+180)%360-180)
        if km<=55 and offset<=event['hfov']/2:
            hits.append(dict(id=other,prior=start<times[0],distance_km=round(km,3),
                             offset=round(offset,3),seconds=start-t,missing_end=not end or end/1000<start))
    return dict(other=sorted(hits,key=lambda item:item['id']),unplaced=sorted(unplaced),
                max_gap=max(gaps),over_minute=sum(g>60 for g in gaps))


def context_pairs(contexts):
    # Two clips can share a third incident even if it was never selected.
    observed = {}
    for key,item in contexts.items():
        for candidate in {key,*[hit['id'] for hit in item['other']]}:
            observed.setdefault(candidate,set()).add(key)
    pairs = {pair for keys in observed.values() for pair in combinations(sorted(keys),2)}
    return [dict(left=a,right=b) for a,b in sorted(pairs)]


def conflicts(rows):
    # Conservative review flags only. Never infer either incident identity
    # or smoke visibility from a discovery time and a nearby location.
    flags = []
    for a,b in combinations(rows,2):
        reasons = []
        if a['day']==b['day'] and a['station']==b['station']:
            reasons.append('same_station_day')
        km = distance(a,b)
        dt = abs(a['reported']-b['reported'])
        if dt<=7*86400 and km<=5:
            reasons.append('nearby_week')
        if dt<=43200 and km<=25:
            reasons.append('nearby_half_day')
        if reasons:
            flags.append(dict(left=a['irwin'],right=b['irwin'],reasons=reasons,
                              distance_km=round(km,3),separation_s=dt))
    return flags


def groups(rows,flags):
    # Entire calendar dates and ambiguous chains must stay together if a later
    # protocol partitions the candidate pool. All records here remain held out.
    dates = {r['irwin']:r['day'] for r in rows}
    require(len(dates)==len(rows))
    parent = {day:day for day in dates.values()}

    def root(k):
        while parent[k]!=k:
            k = parent[k]
        return k

    for pair in flags:
        a,b = root(dates[pair['left']]),root(dates[pair['right']])
        parent[max(a,b)] = min(a,b)
    return {k:root(d) for k,d in dates.items()}


def check_unique(rows):
    for key in ('irwin','official_id','stem','sha256','clock'):
        ids = {r[key] for r in rows}
        require(all(ids) and len(ids)==len(rows))
    require(all(r['acceptance'] is False and r['field_evidence'] is False and not r['hold']
                and r['first_visible'] is None and r['visible_smoke'] is None for r in rows))


def combine(first,archive,second,dest):
    old = verify(first,archive,False)
    original = json.loads(read(first/'links.json',LINKS))
    supplement = json.loads(read(second/'links.json',SUPPLEMENT))
    later = json.loads(read(second/'videos.json',MOVIES))
    prior = {r['stem']:r for r in json.loads(read(archive/'index.json',CLIPS))}
    require(len(supplement)==len(later)==27)
    eligible = [r for r in original if not r['hold']]
    require(len(eligible)==old['clips'])
    for key in ('irwin','official_id','stem','day'):
        require({r[key] for r in original}.isdisjoint(r[key] for r in supplement))
    records = registry(first,second)
    contexts = {}
    rows = []
    all_times = set()
    gaps = Counter()
    for base,plan,collection in ((first,eligible,json.loads(read(first/'videos.json',VIDEOS))),
                                 (second,supplement,later)):
        videos = {v['stem']:v for v in collection}
        require(len(videos)==len(collection))
        for event in plan:
            stem = event['stem']
            v = videos[stem]
            reported = datetime.fromisoformat(event['discovery_utc'])
            require(reported.utcoffset() is not None)
            when = int(reported.timestamp())
            raw = read(base/'clocks'/(stem+'.txt'),v['clock'])
            require(v['camera']==event['instrument'] and v['day']==event['day'])
            times = chronology(raw,event['day'],v['quarter'],when)
            keys = {(v['camera'],t) for t in times}
            require(len(keys)==180 and all_times.isdisjoint(keys))
            all_times.update(keys)
            require(datetime.fromisoformat(v['first']).timestamp()==times[0] and
                    datetime.fromisoformat(v['last']).timestamp()==times[-1])
            require(times[event['nearest_index0']]-when==event['nearest_seconds'])
            intervals = [b-a for a,b in zip(times,times[1:])]
            require(max(intervals)==v['max_gap'] and not v['minute_collisions'])
            require(max(b-a for a,b in zip(times,times[1:]) if a<=when+600 and b>=when-600)==event['gap']<=90)
            gaps.update(intervals)
            if base==second:
                require(event['video']=='mp4/'+stem+'.mp4' and v['full_decoded']==v['frames']==180)
                pin = v['full_sha']
                payload = read(base/event['video'],pin)
                require(len(payload)==v['bytes'])
                del payload
            else:
                pin = prior[stem]['sha256']
            rows.append(dict(event,reported=when,sha256=pin,clock=v['clock'],bytes=v['bytes']))
            contexts[event['irwin']] = context(rows[-1],times,records)
    check_unique(rows)
    flags = conflicts(rows)
    linked = context_pairs(contexts)
    prior_split = groups(rows,flags)
    split = groups(rows,flags+linked)
    adjacent = sum(prior_split[p['left']]!=prior_split[p['right']] for p in linked)
    timing = list(contexts.values())
    require(len(timing)==len(rows))
    require(sum(gaps.values())==len(rows)*179)
    counts = dict(clips=len(rows),frames=len(all_times),days=len({r['day'] for r in rows}),
                  sites=len({r['station'] for r in rows}),cameras=len({r['instrument'] for r in rows}),
                  station_days=len({(r['station'],r['day']) for r in rows}),
                  unseen_sites=len({r['station'] for r in rows if not r['seen_station']}),
                  new_site_clips=sum(not r['seen_station'] for r in rows),
                  over_minute=sum(n for delta,n in gaps.items() if delta>60),maximum_gap=max(gaps),
                  bytes=sum(r['bytes'] for r in rows),possible_pairs=len(flags),date_blocks=len(set(split.values())),
                  flagged_clips=len({pair[k] for pair in flags for k in ('left','right')}),
                  shared_pairs=len(linked),crossing_pairs=adjacent,
                  clips_with_other=sum(any(not h['prior'] for h in c['other']) for c in timing),
                  clips_with_prior=sum(any(h['prior'] for h in c['other']) for c in timing),
                  clips_with_gap_over_minute_near_report=sum(c['max_gap']>60 for c in timing),
                  over_minute_near_report=sum(c['over_minute'] for c in timing),
                  clips_with_unplaced=sum(bool(c['unplaced']) for c in timing),
                  confirmed_visible=0)
    private = dict(clips=CLIPS,first=LINKS,second=SUPPLEMENT,media=MOVIES,flags=flags,blocks=split,
                   registry=REGISTRY,contexts=contexts,linked=linked,
                   eligibility=False,counts=counts,intervals=dict(gaps),events=rows)
    print(json.dumps(counts,sort_keys=True))
    return seal(dest/'holdout.json',private)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('first','archive','second','dest'):
        parser.add_argument(arg,type=Path)
    opts = parser.parse_args()
    print(combine(opts.first,opts.archive,opts.second,opts.dest))

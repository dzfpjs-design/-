"""Preselect unviewed summer wildfire windows without using detector output or imagery."""
import argparse
from collections import Counter, defaultdict
from contextlib import ExitStack
from datetime import datetime
import json
from math import floor, isfinite
from pathlib import Path

from scripts import fire_boundary_archive as old, fire_boundary_review as second
from scripts import fire_cohort_land as land, fire_camera_relief as relief
from scripts import fire_incident_units as units, fire_opened_crosscheck as opened
from scripts import fire_summer_registry as source
from scripts.fire_archive_groups import distance, bearing, context
from scripts.fire_archive_clips import read, ZONE
from scripts.fire_blind_infer import check, freeze
from scripts.fire_blind_server import private_folder
from scripts.fire_relief_views import options, SITES

PLAN = 'cfb5ab7cca555df9f0b3b93ceeb0fbfb99b5ea26c0939b8f02b6ada4d3e28dc1'

def exclusions(root):
    """Only use locked source metadata. Reject entire days shared with development."""
    base = root/'新火情留出-1221'
    used, hashes, camera_days = opened.opened(root)
    days = old.opened_dates(root)
    sites = json.loads(read(base/'sites.js',SITES).decode().split('=',1)[1].strip().rstrip(';'))
    for path,pin in ((base,old.FIRST),(root/'新火情补充-1222',old.SECOND)):
        data = json.loads(read(path/'plan.json',pin))
        days.update(data.get('excluded',[]))
        for row in data['choices']:
            used.add(units.canonical(row['irwin']))
            days.add(row['stem'][:8])
    held = units.locked(root/'林区远景细节-1222/同视场分组/holdout.json',units.HOLDOUT)
    prior = held['events'].copy()
    for cue in held['contexts'].values():
        used.update(units.canonical(v['id']) for v in cue['other'])
        used.update(units.canonical(v) for v in cue['unplaced'])
    previous = root/second.FOLDER
    selections = json.loads(read(previous/'plan.json',old.PLAN))
    inventory = json.loads(read(previous/'inventory.json',second.INVENTORY))
    for entry in inventory['media'].values():
        if entry['status']=='complete':
            hashes.add(entry['files']['mp4'])
    for w in inventory['windows']:
        used.update(x['id'] for x in w['context']['other'])
        used.update(w['context']['unplaced'])
    for row in selections['rows']:
        days.add(row['day'])
        used.add(row['uid'])
        prior.append(dict(reported=row['reported'],**row['point']))
    return sites,days,used,hashes,camera_days,prior


def event(row):
    v = row['view']
    return dict(irwin=row['uid'],day=row['day'],reported=row['reported'],station=v['station'],
                official_id=row['number'],**row['point'],station_lat=v['lat'],station_lon=v['lon'],
                distance_km=v['km'],bearing=bearing(v,row['point']),center_deg=v['azimuth'],hfov=v['hfov'])


def affiliations(row, times, registry):
    e = event(row)
    near = context(e,times,registry)
    ids = {row['uid'], *near['unplaced'], *(v['id'] for v in near['other'])}
    view = row['view']['camera'].casefold()
    keys = {('fire',uid) for uid in ids} | {('day',view,units.utc_day(t)) for t in times}
    return dict(e,keys=keys),near


def cover(layers, geod, point):
    x,y = point
    if not (-126<x<-113 and 30<y<43) or any(
            (floor((x+a)/3)*3,floor((y+b)/3)*3) not in layers
            for a in (-.008,.008) for b in (-.008,.008)):
        return 'unknown'
    return land.dominant(land.profile(layers,geod,x,y)['250'])


def height(geod, surface, a, b):
    for x in range(floor(min(a[0],b[0])-.002),floor(max(a[0],b[0])+.002)+1):
        for y in range(floor(min(a[1],b[1])-.002),floor(max(a[1],b[1])+.002)+1):
            if relief.tile_name(y,x) not in surface.pins:
                return None
    length,z = relief.profile(geod,surface,a,b)
    return round(relief.minimum(z,length,10,relief.RADIUS)[0],2)


def rank(row):
    # Rank only within a local day. A clear sight line is never a smoke label.
    v = row['view']
    h = v['height_m']
    forest = row['initial_cover']==row['mapped_cover']=='10'
    vegetated = all(row[k] in ('10','20','30') for k in ('initial_cover','mapped_cover'))
    return (bool(row['nearby']),row['gap_m']>250,h is None or h>100,
            not forest,not vegetated,(row['size'] or 0)<1,h is None or h>30,
            v['km'], -v['margin'],row['uid'],v['camera'])


def eligible_identity(x, numbers):
    code = x['UniqueFireIdentifier']
    return bool(x['IsValid'] and not x['IsQuarantined'] and not x['CpxID'] and
                not x['IsCpxChild'] and code and numbers[code]==1 and
                x['InitialLatitude'] and x['InitialLongitude'])


def make_plan(root, folder, *, alternates=None):
    from pyproj import Geod
    sites,days,used,_,exposed,prior = exclusions(root)
    geod = Geod(ellps='WGS84')
    surface = relief.Surface(root/'机位通视与同期核验-0212/高程')
    raw = source.records(folder,source.REGISTRY)
    registry = {k:v['attributes'] for k,v in raw.items()}
    numbers = Counter(x['UniqueFireIdentifier'] for x in registry.values())
    skipped,by_day = Counter(),defaultdict(list)
    with ExitStack() as stack:
        layers = land.tiles(root/'独立事件与封存推理-0218/地表覆盖',stack)
        for uid,x in sorted(registry.items()):
            when = x['FireDiscoveryDateTime']//1000
            t = datetime.fromtimestamp(when,ZONE)
            day = t.strftime('%Y%m%d')
            if not source.eligible(t):
                skipped['outside'] += 1
                continue
            if not eligible_identity(x,numbers):
                skipped['identity'] += 1
                continue
            if uid in used or day in days:
                skipped['prior'] += 1
                continue
            point = dict(lon=x['InitialLongitude'],lat=x['InitialLatitude'])
            if any(abs(when-r['reported'])<=604800 and
                   (distance(point,r)<=5 or abs(when-r['reported'])<=43200 and distance(point,r)<=25)
                   for r in prior):
                skipped['near_prior'] += 1
                continue
            p = (point['lon'],point['lat'])
            g = raw[uid].get('geometry') or {}
            q = g.get('x'),g.get('y')
            if not all(isinstance(z,(int,float)) and isfinite(z) for z in (*p,*q)):
                skipped['location'] += 1
                continue
            candidates = []
            for choice in options(geod,sites,p,p):
                code = choice['instrument']
                if any((code.casefold(),units.utc_day(when+s)) in exposed for s in (-1860,0,1860)):
                    continue
                name = choice['site']
                spec = sites[name]['cams'][code]
                camera = dict(lon=choice['point'][0],lat=choice['point'][1])
                v = dict(camera=code,station=name,**camera,km=round(distance(camera,point),3),
                         margin=round(choice['margin'],3),azimuth=spec['azimuth'],hfov=spec['horizontalView'],
                         parts=source.parts(code,when))
                mapped = dict(lon=q[0],lat=q[1])
                if (not 1<=distance(camera,mapped)<=55 or not 1<=v['km']<=55 or
                        abs((bearing(camera,mapped)-v['azimuth']+180)%360-180)>v['hfov']/2-6):
                    continue
                row = dict(uid=uid,number=x['UniqueFireIdentifier'],day=day,reported=when,point=point,
                           view=v,size=x['IncidentSize'],gap_m=round(geod.inv(*p,*q)[2],2))
                # Conservative envelope before we have actual camera clocks.
                info,near = affiliations(row, [when-1860,when-600,when,when+600,when+1860], registry)
                if any(k[0]=='fire' and k[1] in used for k in info['keys']):
                    continue
                row['nearby'] = len(near['other'])+len(near['unplaced'])
                h = [height(geod,surface,choice['point'],target) for target in (p,q)]
                v['height_m'] = max(h) if None not in h else None
                candidates.append(row)
            if not candidates:
                skipped['no_view'] += 1
                continue
            covers = [cover(layers,geod,target) for target in (p,q)]
            for row in candidates:
                row.update(initial_cover=covers[0],mapped_cover=covers[1])
            by_day[day].append(min(candidates,key=rank))
    if alternates is not None:
        # Keep the original best view for each registration, including days
        # already represented. Never substitute a different view after refusal.
        alternates.extend(row for day in sorted(by_day) for row in by_day[day])
    rows = [min(choices,key=rank) for _,choices in sorted(by_day.items())]
    skipped['same_day'] = sum(len(choices)-1 for choices in by_day.values())
    check(len(rows)+sum(skipped.values())==len(registry) and rows)
    return dict(rows=rows,exclusions=dict(skipped),registry=source.REGISTRY,prior=second.INVENTORY,**old.OFFLINE)


def acquire(target):
    from concurrent.futures import ThreadPoolExecutor, as_completed

    def fetch(stem):
        record = old.fetch_part(target,stem)
        if record['status']!='clock_rejected':
            return record['status']
        return old.fetch_part(target,stem,recovery=True)['status']

    private_folder(target)
    plan = json.loads(read(target/'plan.json',PLAN))
    steps = old.sources(plan)
    statuses = Counter()
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(fetch,stem) for stem in steps]
        for n,job in enumerate(as_completed(jobs),1):
            try:
                statuses[job.result()] += 1
            except Exception as exc:
                print(type(exc).__name__,str(exc)[:80],flush=True)
                statuses['interrupted'] += 1
            print(n,len(steps),dict(statuses),flush=True)
    check(not statuses['interrupted'],'Incomplete download. Retry in the same directory.')


def catalogue(root,target):
    planned = json.loads(read(target/'plan.json',PLAN))
    folder = target.parent/'registry'
    check(make_plan(root,folder)==planned,'Candidate list changed')
    _,_,used,hashes,exposed,_ = exclusions(root)
    registry = {k:v['attributes'] for k,v in source.records(folder,source.REGISTRY).items()}
    receipts,clips,recovered = old.media_inventory(target,planned,hashes)
    omitted,windows,current = {},[],{}
    for row in planned['rows']:
        uid = row['uid']
        result = source.select(row,clips)
        if not result:
            omitted[uid] = [receipts[p['stem']]['status'] for p in row['view']['parts']]
            continue
        info,near = affiliations(row,result['epochs'],registry)
        for key in info['keys']:
            if key[0]=='fire':
                check(key[1] not in used,'Prior event')
            else:
                check(key[1:] not in exposed,'Previously exposed frames')
        current[uid] = info
        windows.append(dict(uid=uid,context=near,visible_smoke=None,first_visible=None,**result))
    labels = old.grouped(current,{})
    for w in windows:
        w['block'] = labels[w['uid']]
    check(len(windows)==len({w['source'] for w in windows})>0)
    return dict(plan=PLAN,media=receipts,original_rejections=recovered,omitted=omitted,
                windows=windows,**old.OFFLINE)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('target',type=Path)
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument('--fetch',action='store_true')
    actions.add_argument('--catalogue',action='store_true')
    args = parser.parse_args()
    private_folder(args.target)
    if args.fetch:
        acquire(args.target)
        return
    if args.catalogue:
        data = catalogue(args.root,args.target)
        print(freeze(args.target/'inventory.json',data),len(data['windows']),len(data['omitted']))
        return
    plan = make_plan(args.root,args.target.parent/'registry')
    check(old.digest(plan)==PLAN,'Unexpected change in plan. Do not mix snapshots.')
    print(freeze(args.target/'plan.json',plan),len(plan['rows']),len(old.sources(plan)),plan['exclusions'])


if __name__=='__main__':
    main()

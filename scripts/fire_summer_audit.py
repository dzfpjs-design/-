"""Repeatable intake audit. Read original registry metadata and receipts, never predictions."""
import argparse
from collections import Counter
import json
from math import isfinite
from pathlib import Path

from scripts import fire_summer_intake as intake, fire_summer_registry as source
from scripts.fire_archive_clips import read
from scripts.fire_archive_groups import bearing, distance
from scripts.fire_blind_infer import check, freeze
from scripts.fire_blind_server import private_folder

INVENTORY = '7682793436bba292b275da3caedd566244ef777966ad36749ab6e45741f15a42'
RECEIPT = 'deb4244bbd7230b84d9a03bcac76c5c9029e098d0d22ee6e5a339af93e8fa8c2'
DAY = 86400


def pinned(folder, inventory, receipt):
    check(inventory==INVENTORY and receipt==RECEIPT,'Wrong review collection or model run')
    data = json.loads(read(folder/'inventory.json',INVENTORY))
    plan = json.loads(read(folder/'plan.json',intake.PLAN))
    check(data['plan']==intake.PLAN and plan['registry']==source.REGISTRY)
    return plan,data


def plausible(view, lat, lon):
    if not (lat and lon and isfinite(lat) and isfinite(lon) and -90<=lat<=90 and -180<=lon<=180):
        return None
    point = dict(lat=lat,lon=lon)
    return (distance(view,point)<=55 and
            abs((bearing(view,point)-view['azimuth']+180)%360-180)<=view['hfov']/2)


def lookback(row, window, registry, prior):
    """A missing end date is uncertainty, never proof of a continuing or extinguished fire."""
    start,stop = window['epochs'][0],window['epochs'][-1]
    view = row['view']
    matches,unknown,missing_initial = [],[],0
    for uid,f in sorted(registry.items()):
        a = f['attributes']
        observed = a['FireDiscoveryDateTime']/1000
        if uid==row['uid'] or not start-30*DAY<=observed<=stop:
            continue
        end = a.get('FireOutDateTime')
        if end and observed<=end/1000<start:
            continue
        g = f.get('geometry') or {}
        initial = plausible(view,a['InitialLatitude'],a['InitialLongitude'])
        mapped = plausible(view,g.get('y'),g.get('x'))
        missing_initial += initial is None
        if initial is None and mapped is None:
            unknown.append(uid)
        elif initial or mapped:
            matches.append(dict(uid=uid,initial=initial,mapped=mapped,
                                age_days=int((start-observed)//DAY),prior=uid in prior,
                                end_unknown=not end or end/1000<observed))
    return dict(unplaced=unknown,missing_initial=missing_initial,candidates=matches,
                independent_fires=None,eligible=False)


def audit(root,folder):
    target = folder/'archive'
    private_folder(folder)
    plan,data = pinned(target,INVENTORY,RECEIPT)
    check(data==intake.catalogue(root,target),'The source cohort changed')
    registry = source.records(folder/'registry',source.REGISTRY)
    _,_,prior,_,_,_ = intake.exclusions(root)
    rows = {r['uid']:r for r in plan['rows']}
    contexts = {}
    for w in data['windows']:
        uid = w['uid']
        row = rows[uid]
        extra = lookback(row,w,registry,prior)
        gaps = [b-a for a,b in zip(w['epochs'],w['epochs'][1:])]
        check(len(gaps)==59 and min(gaps)>0)
        contexts[uid] = dict(**extra, gaps_over_minute=sum(s>60 for s in gaps),max_seconds=max(gaps),
                             same_land_class=row['initial_cover']==row['mapped_cover'],
                             tree_both=row['initial_cover']==row['mapped_cover']=='10',
                             # Date relation is not a certificate of training independence.
                             later_than_public_weights=row['day']>'20261030')
    states = Counter(r['status'] for r in data['media'].values())
    return dict(inventory=INVENTORY,registry=source.REGISTRY,plan=intake.PLAN,
                registered=len(registry),days=len(rows),media=dict(states),omitted=len(data['omitted']),
                frames=sum(len(w['epochs']) for w in data['windows']),contexts=contexts,
                review_required=True,accepted_events=0,**intake.old.OFFLINE)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('folder',type=Path)
    args = parser.parse_args()
    report = audit(args.root,args.folder)
    print(freeze(args.folder/'lookback.json',report))
    for c in report['contexts'].values():
        print('tree',c['tree_both'],'later',c['later_than_public_weights'],'over60',c['gaps_over_minute'],
              'nearby',len(c['candidates']),'prior',sum(h['prior'] for h in c['candidates']),
              'unplaced',len(c['unplaced']),'missing_end',sum(h['end_unknown'] for h in c['candidates']))

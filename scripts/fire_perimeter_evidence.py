"""Offline geographic cross-check for the two locked development archives.

Only read agency metadata and existing group membership. No camera media,
inference outputs or reviewer answers enter this join. A positive overlap is
not an onset label, an independent event or authorization to unseal a group.
"""
from collections import Counter, defaultdict
from pathlib import Path

from scripts.fire_blind_infer import check, freeze
from scripts.fire_boundary_archive import PLAN
from scripts.fire_boundary_review import FOLDER, INVENTORY
from scripts.fire_cohort_land import (CALIFORNIA_PIN, corroboration, location_conflict, units,
                                      updates, verified_json)
from scripts.fire_firis_perimeters import load, match, GEOMETRY


def memberships(root):
    archive = verified_json(root/FOLDER/'inventory.json', INVENTORY)
    prior = verified_json(root/'林区远景细节-1222/同视场分组/holdout.json',units.HOLDOUT)
    plan = verified_json(root/FOLDER/'plan.json',PLAN)
    by_id = {v['uid']:v for v in plan['rows']}
    result = {}
    for event in prior['events']:
        key = units.canonical(event['irwin'])
        result[key] = archive['prior_blocks'][key], event
    check(len(result)==len(archive['prior_blocks'])==113)
    for window in archive['windows']:
        key = window['uid']
        item = by_id[key]
        check(key==units.canonical(key) and key not in result)
        result[key] = window['block'],dict(irwin=key, official_id=item['number'],
                                         reported=item['reported'], **item['point'])
    check(len(result)==177 and len({g for g,_ in result.values()})==39)
    return result


def points(entry):
    values = entry['attributes']
    mapped = entry.get('geometry') or {}
    return dict(initial=(values['InitialLongitude'],values['InitialLatitude']),
                mapped=(mapped.get('x'),mapped.get('y')))


def competitors(polygons, registry):
    """Consider every registered point on the same local date, not only camera-linked ones."""
    nearby = defaultdict(set)
    missing = Counter()
    for key, entry in registry.items():
        coords = points(entry)
        stamp = entry['attributes']['FireDiscoveryDateTime']/1000
        batch = match(polygons,name=None,reported=stamp,**coords)
        if any(None in xy for xy in coords.values()):
            missing[batch['day']] += 1
        for item in batch['candidates']:
            if item['initial'] in ('inside','boundary') or item['mapped'] in ('inside','boundary'):
                nearby[item['object_id']].add(key)
    return nearby,missing


def combine(key, candidates, state_points, nearby):
    """Preserve disagreement. Never pick the nearest or silently choose one candidate."""
    links = []
    for p in candidates:
        oid = p['object_id']
        state = [a[oid] for a in state_points]
        if not (p['same_name'] or key in nearby[oid] or
                any(s['relation'] in ('inside','boundary') for s in state)):
            continue
        others = sorted(nearby[oid] - {key})
        concordant = (p['same_name'] and p['geometry_valid'] and p['delta_seconds']>=0
                      and p['initial']==p['mapped']=='inside'
                      and len(state)==1 and state[0]['same_name'] and state[0]['delta_seconds']>=0
                      and state[0]['relation']=='inside')
        links.append(dict(**p, state=state, others=others, three_points=concordant))
    return links


def build(root, directory):
    from pyproj import Geod

    polygons = load(directory)
    registry = updates(root/'独立事件与封存推理-0218/发现与结案')
    agency = verified_json(root/'跨机构火情核对-1219/ca-2026.json', CALIFORNIA_PIN)
    by_code = {v['UniqueId']:v for v in agency}
    check(len(by_code)==len(agency))
    members = memberships(root)
    source = {units.canonical(a['IrwinID']):a for a in units.registry(root) if a.get('IrwinID')}
    names = {k: v.get('IncidentName') for k,v in source.items()}
    nearby,missing = competitors(polygons,registry)
    records = {}
    geod = Geod(ellps='WGS84')
    for key,(group,event) in members.items():
        entry = registry[key]
        check(not location_conflict(event,entry),'Agency snapshot conflicts with the original registration')
        # The archive rounds down to a second. Compare the original millisecond
        # timestamps to preserve the order of reports and survey flights.
        stamp = entry['attributes']['FireDiscoveryDateTime']/1000
        batch = match(polygons,name=names.get(key),reported=stamp,**points(entry))
        state_points = []
        for candidate in corroboration(geod,dict(event,reported=stamp),names,agency)['candidates']:
            v = by_code[candidate['id']]
            # Screen the state point against the same set, even on a date boundary.
            state = match(polygons,name=v['Name'],reported=stamp,
                          initial=(v['Longitude'],v['Latitude']),mapped=None)
            state_points.append({p['object_id']:dict(id=candidate['id'],same_name=p['same_name'],
                relation=p['initial'],delta_seconds=round(p['delta_seconds']-candidate['delta_seconds'],3))
                for p in state['candidates']})
        links = combine(key,batch['candidates'],state_points,nearby)
        records[key] = dict(group=group,day=batch['day'],has_name=bool(names.get(key)),
            in_period=batch['in_period'],same_day=len(batch['candidates']),
            incomplete_locations=missing[batch['day']],
            invalid=[p['object_id'] for p in batch['candidates'] if not p['geometry_valid']],
            links=links)
    linked = [r for r in records.values() if r['links']]
    summary = dict(registrations=len(records),groups=len({r['group'] for r in records.values()}),
        in_period=sum(r['in_period'] for r in records.values()),
        with_same_day=sum(bool(r['same_day']) for r in records.values()),
        related=len(linked),related_groups=len({r['group'] for r in linked}),
        three_points=sum(any(v['three_points'] for v in r['links']) for r in linked),
        polygons=len(polygons),invalid=sum(not p.geometry.is_valid for p in polygons))
    return dict(summary=summary,records=records,geometry=GEOMETRY,inventory=INVENTORY,
                field_evidence=False,training=False,acceptance=False,additional_qualified_fires=0)


if __name__=='__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('snapshot',type=Path)
    parser.add_argument('destination',type=Path)
    args = parser.parse_args()
    data = build(args.root,args.snapshot)
    print(data['summary'],freeze(args.destination,data))

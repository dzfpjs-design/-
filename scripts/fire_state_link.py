"""Cross-reference archived camera records without reading any model output to select cases."""
from collections import Counter, defaultdict
from hashlib import sha256
from math import cos, hypot, radians
from pathlib import Path
from urllib.parse import urlparse
import argparse
import os

from scripts.fire_incident_links import canonical, geometry, position
from scripts.fire_state_archive import date_key, fetch, incident_id, save, verify

CLOCK='6233eb1e6965de193988a153bf263fb5bf65d85611d10c5af71f8287f3194bce'
GROUPS='69f1a3e46ebfc72bfdb4fc9fdd4d937f719767b157c56e60d97d952d2757d322'
IMAGES='077ddd51451e46090a10d84e663bd901bb9d3d5112c6c70eb109fcf30d3e93ba'
RESPONSES='1657bafb420332bc53ece3542733778dbad59fdb3c5fb2f2b61d6224f4e2273e'
# Additional evidence in FIRE_PRIMARY_SOURCES.md. A statistical time study
# cannot silently choose between the two official clocks for this incident.
CONFLICTS={'20200905_ValleyFire':'agency_time_conflict'}


def point_check(rings, origin):
    """Esri even-odd fill, preserving holes and islands. Distances are descriptive only."""
    lat,lon=origin
    scale=cos(radians(lat))
    inside=False
    nearest=float('inf')
    for ring in rings:
        x,y=ring[0]
        for u,v in ring[1:]:
            if (y>lat)!=(v>lat) and lon<x+(lat-y)*(u-x)/(v-y):
                inside=not inside
            dx,dy=(u-x)*scale,v-y
            a,b=(x-lon)*scale,y-lat
            length=dx*dx+dy*dy
            ratio=min(1,max(0,-(dx*a+dy*b)/length)) if length else 0.
            nearest=min(nearest,hypot(a+ratio*dx,b+ratio*dy))
            x,y=u,v
    metres=nearest*111195
    return dict(inside=inside and metres>1,edge_m=round(metres,1),boundary=metres<=1)


def clock_check(clock, frame, view):
    if (frame['file']!=clock['file'] or frame['sha256']!=clock['sha256']
            or frame['timestamp']!=clock['stamp'] or frame['onset']!=clock['onset']
            or frame['group']!=view['group'] or frame['t']!=clock['t']
            or view['onset']!=frame['onset'] or clock['source']!=frame['url']
            or urlparse(frame['url']).hostname!='cdn.hpwren.ucsd.edu'
            or abs(clock['epoch']-frame['onset']-clock['camera_t'])>.001):
        raise ValueError('Clock or frame mismatch')
    return (clock['status'] in {'exact_second','subsecond'} and
            0<=clock['camera_t']<60 and 0<=frame['t']<60)


def link(view, officials, states, rings, camera):
    """Never break a tie using proximity, incident size, or a detector response."""
    name=canonical(view['fire'][9:])
    options=[]
    conflicts=[]
    for q in view['potential']:
        if not (name and q['same_name'] and q['candidate'] and q['unique']):
            continue
        key=incident_id(q['irwin'])
        state=states.get(key,())
        if not key or not state:
            continue
        if len(state)!=1:
            conflicts.append('nonunique_perimeter')
            continue
        row=state[0]
        fid=row['OBJECTID']
        record=officials[key]
        if (record['IsValid']!=1 or record['IncidentTypeCategory']!='WF' or record['CpxID']
                or record['POOState']!='US-CA' or record['UniqueFireIdentifier']!=q['agency_id']
                or canonical(record['IncidentName'])!=name or row['STATE']!='CA' or row['OBJECTIVE']!=1
                or row['COMPLEX_NAME'] or row['COMPLEX_ID'] or canonical(row['FIRE_NAME'])!=name
                or date_key(row['ALARM_DATE'])!=view['fire'][:8]):
            conflicts.append('record_mismatch')
            continue
        geo=geometry(camera,record)
        delta=record['FireDiscoveryDateTime']/1000-view['onset']
        if not geo['within'] or geo['inconsistent'] or abs(delta)>7200:
            conflicts.append('location_or_time')
            continue
        primary=position(record['InitialLatitude'],record['InitialLongitude'])
        mapped=position(record['mapLatitude'],record['mapLongitude'])
        point=primary or mapped
        test=point_check(rings[fid],point)
        options.append(dict(irwin=key,object_id=fid,agency_id=q['agency_id'],origin=point,
                            mapped=mapped,map_check=point_check(rings[fid],mapped) if mapped else None,
                            initial=bool(primary),discovery_offset=delta,**test,**geo))
    if len(options)>1 or conflicts:
        return None,sorted(set(conflicts+(['multiple_perimeters'] if len(options)>1 else [])))
    if not options:
        return None,['no_state_link']
    return options[0],[]


def partition(reports):
    counts=Counter(row['pair']['irwin'] for row in reports if row['pair'])
    for row in reports:
        reasons=row['issues']
        if (pair:=row['pair']):
            if counts[pair['irwin']]!=1:
                reasons.append('shared_id')
            if not pair['inside']:
                reasons.append('boundary' if pair['boundary'] else 'outside')
        row['inside_match']=not reasons
        if pair and (not pair['initial'] or not pair['map_check'] or not pair['map_check']['inside']):
            reasons.append('point_not_repeated')
        if row['ambiguous']:
            reasons.append('multiple_ids')
        if row['other']:
            reasons.append('other_candidates')
        if not row['eligible']:
            reasons.append('model_overlap')
        if not row['clock_ok']:
            reasons.append('time_uncertain')
        if row['fire'] in CONFLICTS:
            reasons.append(CONFLICTS[row['fire']])
        row['strict']=not reasons
    return reports


def audit(root, download=False):
    base=root/'事故核对'
    views,off,cameras,table,rings,years=fetch(base,download=download)
    verified=verify((base/'隔离审计/eligibility.json').read_bytes(),GROUPS)['rows']
    clocks=verify((base/'一手摄影/clock.json').read_bytes(),CLOCK)
    frames=verify((root/'样本库/manifest.json').read_bytes(),IMAGES)
    labels={v['group']:v['eligible'] for v in verified}
    by_view={v['group']:v for v in views if v['status'] in ('consistent','multiple_names')}
    if len(clocks)!=len(by_view) or set(by_view)!={c['group'] for c in clocks}:
        raise ValueError('Incomplete camera clock audit')
    officials={incident_id(record['IrwinID']):record for record in off
               if record['IncidentTypeCategory']=='WF' and record['IsValid']==1 and record['POOState']=='US-CA'}
    states=defaultdict(list)
    for state in table.values():
        if (key:=incident_id(state['IRWINID'])):
            states[key].append(state)
    reports=[]
    for c in clocks:
        group=c['group']
        v=by_view[group]
        first=min((f for f in frames if f['group']==group and f['t']>=0),key=lambda f:f['t'])
        stamp_ok=clock_check(c,first,v)
        for f in (i for i in frames if i['group']==group):
            if sha256((root/'样本库'/f['file']).read_bytes()).hexdigest()!=f['sha256']:
                raise ValueError('Original photograph changed')
        pair,issues=link(v,officials,states,rings,cameras[v['view']])
        ids=[item['agency_id'] for item in v['potential'] if item['same_name']]
        other=sum(1 for item in v['potential'] if item['candidate'] and not item['same_name'])
        reports.append(dict(group=group,fire=v['fire'],view=v['view'],pair=pair,issues=issues,
                            ids=ids,other=other,ambiguous=len(ids)>1,eligible=labels[group],
                            clock_ok=stamp_ok,archive_t=first['t'],display_t=c['camera_t'],
                            clock_status=c['status']))
    return dict(years=years,polygons=len(rings),rows=partition(reports))


def score(selected, responses):
    index={v['group']:v for v in responses['all']['details']}
    if len(index)!=len(responses['all']['details']):
        raise ValueError('Duplicate model result')
    groups=[index[g] for g in sorted(selected)]
    data={}
    for method in responses['all']['responses']:
        values=[(r['prior'][method],r['seconds'][method]) for r in groups]
        data[method]=dict(before=sum(bool(a) for a,b in values),
            first_under_60=sum(not a and b is not None and 0<=b<60 for a,b in values),
            first_at_60=sum(not a and b==60 for a,b in values),
            within_600=sum(not a and b is not None and 0<=b<=600 for a,b in values))
    return dict(groups=len(groups),methods=data)


def run(root, *, download=False):
    report=audit(root,download)
    base=root/'事故核对'
    out=base/'州记录'
    seal=save(out/'关联.json',report)
    # Seal partitions before opening the prior score archive.
    prior=verify((base/'WFIGS-geo/responses-with-history.json').read_bytes(),RESPONSES)
    groups={name:{v['group'] for v in report['rows'] if v[name]}
            for name in ('pair','inside_match','strict')}
    result=dict(snapshot=seal,cohorts={k:score(s,prior) for k,s in groups.items()})
    print('evidence',seal,'responses',save(out/'响应.json',result))
    print('groups', {k:len(s) for k,s in groups.items()})
    return report,result


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('root',type=Path)
    p.add_argument('--download',action='store_true')
    args=p.parse_args()
    os.umask(0o077)
    run(args.root.resolve(),download=args.download)

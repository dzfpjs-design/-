"""Associate already-opened CITE-R development views without using smoke predictions as keys."""
from collections import Counter, defaultdict
from itertools import pairwise
import os
from pathlib import Path
import sys
from urllib.parse import unquote
from uuid import UUID

from scripts import fire_cross_registry as cr, fire_cite_score as cite, fire_tube_boxes as boxes
from scripts.fire_cite_archive import check
from scripts.fire_incident_map import extract
from scripts.fire_occurrence_source import digest, publish, verified_json

SITES = '69bf5c2798947575c65a1011790a7a471dfde1da657a0263be296ae7bdcb0e37'
API = '83bd65760f7d603a5dc22b5a48249d22a253925dd376c8facbf2eee906574f9e'
WINDOW = 900
METHODS = ('yolo11n','yolov8s','temporal','smokeynet')


def link(row,record,series):
    if not series or row['camera']!=series['camera'] or row['name']!=series['seq']:
        return
    stamps = [x['epoch'] for x in record['frames']]
    if (stamps[0],stamps[-1],len(stamps))!=(series['first_epoch'],series['last_epoch'],series['n_frames']):
        return
    check(record['name']==row['name'] and row['human']==record['human'] and
          row['split']==record['split'] and row['split'] in ('train','val'),'Different source or split')
    for frame in record['frames']:
        stem = unquote(frame['original']).removesuffix('.jpg')
        epoch,offset = map(int,stem.split('_'))
        check(epoch==frame['epoch']==series['t0']+offset, 'Clock discrepancy')
    return series['event']


def catalogue(root,raw,out,download):
    old = verified_json(raw/'comparison.json',boxes.LEGACY)
    clock,images,_ = cite.validate_sources(raw)
    rows = [r for r in old['records'] if r['retained'] and r['role']=='onset' and r['split'] in ('train','val')]
    check(len({a['key'] for a in rows})==len(rows)==109,'Wrong development sample')
    series,fires,resolved,audit,match = cr.external(root/cr.OUT,{},False)
    refs = {f:str(UUID(v['truth']['irwin'])) for f,v in resolved.items() if v['tier'] in ('confirmed','probable')}
    joins = {}
    for a in rows:
        name = a['name']
        event = link(a,clock[a['key']],series.get(name))
        if event not in refs:
            continue
        check(name in fires[event]['sequences'] and cr.day(series[name]['t0'])==event[:8],
              'Unverified camera assignment')
        joins[name] = event
    ids = sorted(set(joins.values()))
    check((len(joins),len(ids),len({refs[k] for k in ids}))==(45,29,29), 'Ambiguous fire keys')
    check(all(list(refs.values()).count(refs[k])==1 for k in ids),'ID repeated in wider catalogue')
    ledger = {}
    folder = out/'agencies'
    folder.mkdir(exist_ok=True,mode=0o700)
    federal,state = cr.registries(folder,fires,ids,ledger,download)
    if download:
        publish(folder/'api.json',ledger)
    check(verified_json(folder/'api.json',API)==ledger,'Agency snapshot changed')
    perimeter = cr.state_archive(root,ids,{})
    raw_map = (root/'新火情留出-1221/sites.js').read_bytes()
    check(digest(raw_map)==SITES,'Camera map changed')
    lenses = extract(raw_map.decode(),[dict(view=series[name]['camera']) for name in joins])['by_view']
    agencies,lines = {},{}
    for event in ids:
        claim = resolved[event]
        key = refs[event]
        candidates = [w for w in federal if w.get('IrwinID') and str(UUID(w['IrwinID']))==key]
        check(len(candidates)==1,'Non-unique agency identity')
        row, = candidates
        dispatch = row['UniqueFireIdentifier']
        check(row['IsValid']==1 and row['IncidentTypeCategory']=='WF' and not row['CpxID'] and dispatch and
              sum(w['UniqueFireIdentifier']==dispatch for w in federal)==1,'Conflicting incident')
        archive,issues = cr.agency_keys(row,perimeter)
        direct = len(archive)==1 and archive[0]['irwin_match']
        if not direct:
            issues.append('no_unique_perimeter_id')
        page = match[event]['best']
        site = None
        if page and audit[event]['corresponds']:
            site = cr.match_agencies(event,row['IrwinID'],page,federal,state,perimeter,fires[event]['t0_median'])
            issues.extend(site['issues'])
        else:
            issues.append('no_corresponding_page')
        if row['IncidentName']!=claim['truth']['name'] or int(cr.discovered(row))!=claim['truth']['discovery_epoch']:
            issues.append('changed_federal_record')
        if claim['tier']!='confirmed':
            issues.append('association_by_time_and_direction')
        agencies[key] = dict(event=event, dispatch=dispatch, name=row['IncidentName'],tier=claim['tier'],
                            discovered=cr.discovered(row),irwin_match=direct,issues=sorted(set(issues)),
                            state_rows=archive,page=site['calfire'] if site else None)
        for name,f in joins.items():
            if event!=f:
                continue
            seq = series[name]
            view = lenses[seq['camera']]
            geom = cr.geometry(view,row)
            zero = seq['t0']
            flags = []
            if not geom['within'] or geom['inconsistent']:
                flags.append('uncertain_direction_or_range')
            if abs(zero-cr.discovered(row))>7200:
                flags.append('outside_two_hours')
            if site and isinstance(site['federal'],dict):
                report = cr.sightline(dict(zero=zero,lens=view),site,federal)
                flags.extend(report['issues'])
            else:
                report = None
            lines[name] = dict(id=key,geometry=geom,issues=sorted(set(flags)),sightline=report,
                               archive_zero=zero,station=seq['site'],camera=seq['camera'])
    return old,rows,images,clock,agencies,lines


def pairs(records,method):
    """A time-only upper bound; no matching key, onset, or registry fields affect the order."""
    at = sorted((v['first'][method],k) for k,v in records.items() if v['first'][method] is not None)
    result = []
    for (t,a),(s,b) in pairwise(at):
        one,two = records[a],records[b]
        if s-t>WINDOW or one['camera']==two['camera']:
            continue
        x,y = one['event'],two['event']
        relation = 'unknown' if not x or not y else 'matching' if x==y else 'different'
        result.append(dict(a=a,b=b,gap=s-t,tie=s==t,relation=relation,
                           premature=t<one['R'] or s<two['R']))
    return result


def earliest(items,method):
    """The first recorded alert must follow confirmation in its own view.

    If two simultaneous views disagree, neither can retroactively repair the other.
    """
    start = min(v['L'] for v in items)
    end = min(v['R'] for v in items)
    first = min((v['first'][method] for v in items if v['first'][method] is not None),default=None)
    opening = [v for v in items if first is not None and v['first'][method]==first]
    early = any(first<v['R'] for v in opening)
    full = all(v['ready'][method] for v in items)
    return dict(first=first,L=start,R=end,views=len(items),early=early,coverage=full,
                supported=bool(opening) and not early,
                bounded_60=bool(opening) and not early and full and first<=start+60)


def run(root,raw,out,download=False):
    old,rows,images,clock,agencies,lines = catalogue(root,raw,out,download)
    # Lock assignments separately, without scores or human onset labels.
    publish(out/'joins.json',dict(sites=SITES,sources=API,registries=agencies,views=lines,
                                 acceptance=False,field_evidence=False))
    packet = verified_json(raw/'replay/index.json',old['predictions'])
    recipe = verified_json(raw/'replay/plan.json',cite.RUN)
    check(packet['run']==cite.RUN,'Unfrozen inference')
    firsts = {}
    incident = defaultdict(list)
    for r in rows:
        key,name,human = r['key'],r['name'],r['human']
        image = images[key]
        check(all(s.startswith(('pyronear2025/data/train/','pyronear2025/data/val/')) for s in image['source']),
              'Outside opened archive')
        frames = cite.packet(raw/'replay',key,image,cite.RUN,packet['views'][key])
        stamps = [t['epoch'] for t in clock[key]['frames']]
        for t,v,pic in zip(stamps,frames,image['frames'],strict=True):
            check(v['epoch']==t-stamps[0] and pic['sha256']==v['sha256'],'Wrong frame')
            boxes.read(raw,dict(file=pic['file'],sha=pic['sha256']))
        votes = [cite.decisions(f,recipe['recipe']['thresholds'][1]) for f in frames]
        first,ready = {},{}
        for m in METHODS:
            flags = [v[m] for v in votes]
            check(cite.onset(stamps,flags,human)==r['methods'][m],'Baseline changed')
            first[m] = next((t for t,v in zip(stamps,flags,strict=True) if v),None)
            ready[m] = (not r['prior_group_in_range'] and human['group_first']==stamps[0] and
                        all(v is not None for t,v in zip(stamps,flags,strict=True) if t<=human['R']))
        matched = lines.get(name,{}).get('id')
        firsts[key] = dict(event=matched,camera=r['camera'],name=name,L=human['L'],R=human['R'],
                           first=first,ready=ready)
        if matched:
            incident[matched].append(firsts[key])
    summary,results = {},{}
    for method in METHODS:
        timing = {k:earliest(group,method) for k,group in incident.items()}
        adjacent = pairs(firsts,method)
        same = [a for a in adjacent if a['relation']=='matching']
        summary[method] = dict(views=sum(v['first'][method] is not None for v in firsts.values()),
                               by_event={k:sum(v[k] for v in timing.values()) for k in
                                         ('early','coverage','supported','bounded_60')},
                               candidate_count=len(timing),adjacent=dict(Counter(a['relation'] for a in adjacent)),
                               premature_same=sum(a['premature'] for a in same))
        results[method] = dict(by_event=timing,adjacent=adjacent)
    result = dict(joins=digest((out/'joins.json').read_bytes()), source=boxes.LEGACY,
                  views=firsts, results=results,summary=summary, training=False,
                  field_evidence=False, acceptance=False)
    publish(out/'camera.json',result)
    print('groups',len(incident),'multi',sum(len(v)>1 for v in incident.values()),
          'state ID',sum(v['irwin_match'] for v in agencies.values()),digest((out/'camera.json').read_bytes()))


if __name__=='__main__':
    os.umask(0o077)
    run(*map(Path,sys.argv[1:4]),download=sys.argv[4:]==['--fetch'])

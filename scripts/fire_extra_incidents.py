"""Cross-check frozen FIgLib camera clocks against public California incident sources.

This script never reads predictions or image content. A same-name sighting is not
a confirmed smoke location. Keep the candidate and strict event counts separate.
"""
import argparse
from collections import Counter, defaultdict
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
from urllib.parse import parse_qs, urlencode, urlsplit
from zoneinfo import ZoneInfo

from scripts import fire_incident_source as wfigs
from scripts import fire_state_archive as frap
from scripts.fire_extra_source import times
from scripts.fire_incident_links import MAP, canonical, distance_bearing, geometry, position, resolve
from scripts.fire_state_link import point_check

PLAN = '9608be94b33112f86da12bab8f488afafac347758589868e0bb3a2f6eeed5267'
SITES = '69bf5c2798947575c65a1011790a7a471dfde1da657a0263be296ae7bdcb0e37'
PINS = {
    'omitted': 'd266e9b9a68c9671afb2d8781c4236cb07612406e4420cc1556b18b962438420',
    'wfigs': 'af30963602b4c5dd1415e45065d0effce2aa6e9e7fac1b0aa5e2230b1a8b42cf',
    'counts': '749ca7332e9e6a31451c6372b7c771b55e6ec4ad4e9f300dccf8bbcb93d95977',
    'annual': 'e65fe6f159d0dab3b0764a144308bb9515cb4039ccb1a12a1dfe32a2d3492ff0',
    'perimeter': '2128609e918185932ad01ad363ef0c5ddbbb1a0a788d09ed4e0fce504cde6ba4',
}
ANNUAL = 'https://www.fire.ca.gov/umbraco/api/IncidentApi/List?inactive=true&year='
YEARS = (2020, 2022, 2023, 2024)
LOCAL = ZoneInfo('America/Los_Angeles')


def check(ok, message):
    if not ok:
        raise ValueError(message)


def checksum(data):
    return sha256(data).hexdigest()


def verify_bundle(key, files):
    actual = ''.join(checksum(f.read_bytes()) for f in sorted(files))
    check(checksum(actual.encode()) == PINS[key], f'{key} snapshot changed')


def document(path, url, download, *, original=False):
    if not path.is_file() and download:
        raw = subprocess.run(['curl', '-q', '-fsS', '--max-time', '50', '--max-filesize',
                              '16777216', '--retry', '2', url], check=True, capture_output=True).stdout
        data = json.loads(raw)
        check(not isinstance(data, dict) or 'error' not in data, 'Rejected source query')
        if original:
            frap.store(path, raw)
        else:
            frap.save(path, data)
    return json.loads(path.read_bytes())


def registry(out, views, download):
    spans = wfigs.windows(views)
    files, counts, incidents, sources = [], [], [], []
    (out / 'wfigs').mkdir(exist_ok=True)
    for i in range(0, len(spans), 4):
        sub = spans[i:i+4]
        url = wfigs.query(sub)
        where, = parse_qs(urlsplit(url).query)['where']
        query = wfigs.SERVICE + '?' + urlencode(dict(where=where, f='json', returnCountOnly='true'))
        packet = wfigs.collect(out / 'wfigs', sub, download)
        count = out / 'counts' / (checksum(query.encode()) + '.json')
        check(document(count, query, download)['count'] == len(packet), 'Incident count mismatch')
        counts.append(count)
        files.append(out / 'wfigs' / (checksum(url.encode()) + '.json'))
        incidents.extend(packet)
        sources.append(dict(records=url, count=query))
    verify_bundle('wfigs', files)
    verify_bundle('counts', counts)
    ids = [frap.incident_id(v['IrwinID']) for v in incidents]
    check(None not in ids and len(set(ids)) == len(set(v['OBJECTID'] for v in incidents)) == len(ids),
          'Missing or repeated federal incident ID')
    return incidents, sources


def civil(when):
    return datetime.fromtimestamp(when, LOCAL).strftime('%Y%m%d')


def archives(root, out, results, download):
    directory = root / '事故核对' / '州记录' / '原始记录'
    years, bulletins, index = [], [], {}
    for year in YEARS:
        file = out / f'calfire{year}'
        packet = document(file, ANNUAL + str(year), download, original=True)
        years.append(file)
        for item in packet:
            start = datetime.fromisoformat(item['Started'].replace('Z', '+00:00'))
            check(start.tzinfo is not None, 'Unzoned state timestamp')
            if item['Type'] in ('Fire', 'Wildfire'):
                bulletins.append(dict(item, day=civil(start.timestamp()), epoch=start.timestamp()))
        fields = dict(where='YEAR_='+str(year), outFields=frap.FIELDS, orderByFields='OBJECTID',
                      returnGeometry='false', f='json')
        data = frap.source(directory, 'table'+str(year), fields, False)
        check(not data.get('exceededTransferLimit'), 'Incomplete state table')
        for entry in data['features']:
            row = entry['attributes']
            check(row['YEAR_'] == year and row['OBJECTID'] not in index, 'Repeated state record')
            index[row['OBJECTID']] = row
    verify_bundle('annual', years)
    wanted = {frap.incident_id(q['irwin']) for v in results for q in v['potential'] if q['same_name']}
    selected = sorted(i for i, v in index.items() if frap.incident_id(v['IRWINID']) in wanted)
    shapes, files, queries = {}, [], []
    for i in range(0, len(selected), 3):
        batch = selected[i:i+3]
        args = dict(objectIds=','.join(map(str, batch)), outFields=frap.FIELDS, outSR=4326,
                    returnGeometry='true', f='json')
        url = frap.SERVICE + '/query?' + urlencode(args)
        path = out / 'perimeter' / (checksum(url.encode()) + '.json')
        packet = document(path, url, download)
        shapes.update(frap.shapes(packet, batch, index))
        files.append(path)
        queries.append(url)
    verify_bundle('perimeter', files)
    return index, shapes, bulletins, queries


def view(row):
    day = row['day']
    check(civil(row['zero']) == day and row['group'].startswith(day)
          and row['group'].endswith('-' + row['camera'])
          and row['camera'].startswith(row['site'] + '-'), 'Camera or local day mismatch')
    check(row['frames'] and all(f['stamp'] - f['t'] == row['zero'] for f in row['frames']),
          'Inconsistent camera clock')
    # Only this label denotes a time qualifier. Preserve numeric fire names, e.g. Border32.
    name = {'Jimfire-0921': 'Jimfire'}.get(row['incident'], row['incident'])
    return dict(group=row['group'], fire=day + '_' + name, view=row['camera'], onset=row['zero'])


def camera(sites, row):
    site = sites.get(row['site'], {})
    lens = site.get('cams', {}).get(row['camera'], {})
    return dict(latitude=site.get('lat'), longitude=site.get('long'),
                azimuth_deg=lens.get('azimuth'), horizontal_view_deg=lens.get('horizontalView'),
                match='published_view' if lens else 'unknown')


def dispatch_match(record, state):
    parts = record['UniqueFireIdentifier'].split('-')
    return bool(len(parts) == 3 and parts[0] == str(state['YEAR_'])
                and parts[1] == 'CA' + state['UNIT_ID'] and parts[2].isdigit()
                and str(state['INC_NUM']).isdigit() and int(parts[2]) == int(state['INC_NUM']))


def compare(item, row, states, rings, public, lens):
    key = frap.incident_id(item['irwin'])
    day = civil(row['FireDiscoveryDateTime']/1000)
    mapped = position(row['mapLatitude'], row['mapLongitude'])
    initial = position(row['InitialLatitude'], row['InitialLongitude'])
    name = canonical(row['IncidentName'])
    matches = [n for n in states.values() if frap.incident_id(n['IRWINID']) == key]
    press = [v for v in public if v['day'] == day and canonical(v['Name']) == name]
    result = dict(**item, state_ids=[n['OBJECTID'] for n in matches],
                  public_urls=[v['Url'] for v in press], incident_day=day)
    issues, point = [], None
    if not item['candidate']:
        issues.append('view_distance_or_clock')
    if not item['unique']:
        issues.append('complex_or_duplicate_dispatch')
    if len(press) != 1:
        issues.append('multiple_public_pages' if press else 'no_public_page')
    else:
        page, = press
        point = position(page['Latitude'], page['Longitude'])
        delta = page['epoch'] - row['FireDiscoveryDateTime']/1000
        result.update(calfire_offset_seconds=delta,
                      calfire_to_map_km=round(distance_bearing(point, mapped)[0], 3) if mapped and point else None)
        if abs(delta) >= 60:
            issues.append('public_clock_difference')
    if len(matches) != 1:
        issues.append('no_single_perimeter')
    else:
        state, = matches
        boundary = rings[state['OBJECTID']]
        result.update(state_day=frap.date_key(state['ALARM_DATE']), state_incident=state['INC_NUM'])
        if state['COMPLEX_ID'] or state['COMPLEX_NAME'] or state['OBJECTIVE'] != 1:
            issues.append('state_complex_or_other')
        if canonical(state['FIRE_NAME']) != name or state['STATE'] != 'CA' or day != result['state_day']:
            issues.append('state_name_or_date')
        if not dispatch_match(row, state):
            issues.append('dispatch_mismatch')
        for label, origin in [('initial', initial), ('map', mapped), ('public', point)]:
            if origin:
                lat, lon = origin
                direction = geometry(lens, dict(InitialLatitude=lat, InitialLongitude=lon,
                                                 mapLatitude=lat, mapLongitude=lon))
                if not direction['within']:
                    issues.append(label + '_outside_view')
            hit = point_check(boundary, origin) if origin else None
            result[label] = hit
            if not hit or not hit['inside']:
                issues.append(label + ('_missing' if not hit else '_not_inside'))
    return dict(result, issues=issues)


# Keep the archive/agency cross-reference independent from coordinate quality.
# Minute differences still disqualify strict timing. No tolerance around the
# polygon is added, and competing cameras or events are never resolved by score.
POSITION_ONLY = {'public_clock_difference', 'no_public_page',
                 *(label + suffix for label in ('initial', 'map', 'public')
                   for suffix in ('_missing', '_not_inside'))}


def classify(v, federal, states, rings, public, lens, alternate):
    named, near = [], []
    for q in v['potential']:
        if q['candidate']:
            near.append(frap.incident_id(q['irwin']))
        if q['same_name']:
            named.append(compare(q, federal[frap.incident_id(q['irwin'])], states, rings, public, lens))
    reasons = []
    if alternate and alternate['delta_seconds'] > 60:
        reasons.append('multiple_onsets_over_one_minute')
    matched = None
    if v['public_view'] != 'published_view':
        reasons.append('unpublished_camera')
    if len(near) > 1:
        reasons.append('other_fires_in_view')
    if len(named) != 1:
        reasons.append('no_matching_name' if not named else 'multiple_named_incidents')
    else:
        option, = named
        reasons.extend(option['issues'])
        if option['incident_day'] != v['fire'][:8]:
            reasons.append('different_camera_day')
        elif option['candidate'] and option['unique']:
            matched = frap.incident_id(option['irwin'])
    identity_issues = [why for why in reasons if why not in POSITION_ONLY]
    strict = bool(matched and not reasons)
    agency = federal[matched]['UniqueFireIdentifier'] if matched else None
    return dict(status='verified' if strict else 'review' if named or near else 'unresolved',
                irwin=matched if strict else None, agency_id=agency if strict else None,
                strict=strict, issues=reasons, matched_irwin=matched, matched_agency=agency,
                corroborated=bool(matched and not identity_issues), identity_issues=identity_issues,
                alternate=alternate,
                day=v['fire'][:8], camera=v['view'], zero=v['onset'], named=named,
                candidates_in_view=near)


def grouped(views, level):
    groups = defaultdict(list)
    for group, v in views.items():
        if level != 'matched' and not v[level]:
            continue
        key = v['matched_irwin']
        if key:
            groups[key].append(group)
    result = {}
    for key, members in groups.items():
        days = {views[g]['day'] for g in members}
        codes = {views[g]['matched_agency'] for g in members}
        check(len(days) == len(codes) == 1, 'Conflicting day or dispatch for shared ID')
        result[key] = dict(day=days.pop(), agency_id=codes.pop(), groups=sorted(members))
    return result


def check_plan(root, download=False):
    work = root / '独立首烟时序-1219'
    out = work / 'official'
    out.mkdir(parents=True, exist_ok=True)
    inventory = frap.verify((work/'plan.json').read_bytes(), PLAN)
    plan = inventory['selected']
    aliases = [work/'catalog'/name/'index.html' for name in inventory['omitted']]
    verify_bundle('omitted', aliases)
    alternatives = {}
    for path in aliases:
        label = path.parent.name
        primary, = [v for v in plan if v['day'] == label[:8] and label.endswith('-' + v['camera'])]
        late, _ = times(path.read_text())
        check(primary['zero'] < late and primary['group'] not in alternatives, 'Conflicting later archive')
        alternatives[primary['group']] = dict(group=label, zero=late, delta_seconds=late-primary['zero'])
    check(len({v['group'] for v in plan}) == len(plan), 'Repeated camera folder')
    source = (root / '待核原片-1218' / 'sites.js').read_bytes()
    check(checksum(source) == SITES, 'A different camera directory is installed')
    raw = source.decode()
    sites, _ = json.JSONDecoder().raw_decode(raw[raw.index('{'):])
    cameras = {v['camera']: camera(sites, v) for v in plan}
    views = [view(v) for v in plan]
    records, queries = registry(out, views, download)
    index = {frap.incident_id(q['IrwinID']): q for q in records}
    # resolve flags shared IDs; retain them here and aggregate exactly once, never per camera.
    results = resolve(views, records, cameras)
    states, rings, public, polygons = archives(root, out, results, download)
    reports = {v['group']: classify(v, index, states, rings, public, cameras[v['view']],
                                    alternatives.get(v['group'])) for v in results}
    return dict(plan=PLAN, sources=dict(sites=MAP, federal=queries, state=frap.SERVICE,
                                      perimeters=polygons, public=[ANNUAL+str(y) for y in YEARS]),
                pins=dict(PINS, sites=SITES, tables={str(y): frap.HASHES['table'+str(y)] for y in YEARS}),
                federal_rows=len(records), views=reports, cameras=cameras,
                matched_events=grouped(reports, 'matched'), corroborated_events=grouped(reports, 'corroborated'),
                events=grouped(reports, 'strict'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    parser.add_argument('--download', action='store_true')
    args = parser.parse_args()
    os.umask(0o077)
    result = check_plan(args.archive, args.download)
    path = args.archive / '独立首烟时序-1219' / 'official' / 'identity.json'
    print(frap.save(path, result))
    print(Counter(r['status'] for r in result['views'].values()),
          'matched', len(result['matched_events']), 'corroborated', len(result['corroborated_events']),
          'strict', len(result['events']))


if __name__ == '__main__':
    main()

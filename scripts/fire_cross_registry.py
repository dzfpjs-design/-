"""Recheck archived camera series against two registries. No inference or live evidence."""
import argparse
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from html import escape
from io import BytesIO
import json
import os
from pathlib import Path
import re
import subprocess
from urllib.parse import unquote, urlencode
from zoneinfo import ZoneInfo

from PIL import Image

from scripts.fire_corpus import BASE
from scripts.fire_incident_links import canonical, distance_bearing, geometry, position
from scripts.fire_incident_source import SERVICE, validate, FIELDS

VERSION = 'c62feed1d9d274ebcac996735f40e8d250bdf871'
PUBLIC_SHA = '0cc324f89ec357ff72663bc936692fb993590368c12dd9e4c2d9b06fb12d10f4'
INDEX = f'https://raw.githubusercontent.com/rharnish/plume-triangulation/{VERSION}/data/meta/all/'
PINS = {
    'sequences': '45f955e81c899b44205fa67f52224900c8cbd1f1621f8acda6dbb4e7b54ea5a7',
    'fires': 'd5fd9654ecfdd9370acb3a672bcca21d63108676480aaeb899f4a36531287b31',
    'resolved': 'a06f49c0b15486e91bcaf714d941e4f0610246e8c208c69f5334cf05a00d2077',
    'calfire': '586edcdb7edca8893932cb5aaeaf2ec0da78a23478ec9ff35906acddfeef19c5',
}
CALI = 'https://incidents.fire.ca.gov/umbraco/api/IncidentApi/List?inactive=true&year='
ZONE = ZoneInfo('America/Los_Angeles')
OUT = '跨机构火情核对-1219'
STAGES = ('train', 'valid', 'test', 'unseen_date', 'preflight')
LIBRARY = '样本库'
UNSEEN = '独立首烟'
ADDED = '新增序列/hpwren'
EXTRA = '独立首烟时序-1219'
INPUTS = [LIBRARY+'/'+k+'.json' for k in ('manifest', 'development', 'holdout')] + [
    k+'/inputs.json' for k in (ADDED, '首分钟补标/extra', '跟踪核验', UNSEEN)]


def require(ok, note):
    if not ok:
        raise ValueError(note)


def sha(raw):
    return sha256(raw).hexdigest()


def encoded(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(',', ':'),
                      allow_nan=False).encode()


def save(path, raw):
    if path.exists():
        require(path.read_bytes() == raw, f'Frozen snapshot differs: {path.name}')
        return
    partial = path.with_suffix('.partial')
    with partial.open('wb') as out:
        out.write(raw)
        out.flush()
        os.fsync(out.fileno())
    partial.replace(path)


def snapshot(out, name, url, ledger, download, pin=None):
    path = out/name
    if not path.exists():
        require(download, f'Missing public snapshot: {name}')
        result = subprocess.run(['curl', '-q', '--silent', '--show-error', '--fail',
                                 '--proto', '=https', '--max-time', '25', '--retry', '1',
                                 '--max-filesize', '4000000', '--write-out', '%{http_code}', url],
                                capture_output=True, check=True)
        require(result.stdout[-3:] == b'200', 'Unexpected source')
        raw = result.stdout[:-3]
    else:
        raw = path.read_bytes()
    require(0 < len(raw) <= 4_000_000 and (not pin or sha(raw) == pin), f'Changed snapshot: {name}')
    value = json.loads(raw)
    require(value and (isinstance(value, list) or not (value.get('error') or
            value.get('exceededTransferLimit'))), f'Incomplete response: {name}')
    if not path.exists():
        save(path, raw)
    ledger[name] = dict(url=url, sha256=sha(raw))
    return value


def external(out, ledger, download):
    data = {key: snapshot(out, key+'.json', INDEX+key+'.json', ledger, download, pin)
            for key, pin in PINS.items()}
    return ({i['seq']: i for i in data['sequences']},
            {i['fire_id']: i for i in data['fires']},
            {i['fire_id']: i for i in data['resolved']},
            {i['fire_id']: i for i in data['calfire']['audit']},
            {i['fire_id']: i for i in data['calfire']['matches']})


def utc(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc)


def registries(out, fires, selection, ledger, download):
    # Only public dates from the pinned public index go to agency APIs.
    dates = sorted({utc(fires[f]['t0_median']).date() for f in selection})
    ca, federal = [], {}
    for year in sorted({int(f[:4]) for f in selection}):
        rows = snapshot(out, f'ca-{year}.json', CALI+str(year), ledger, download)
        require(isinstance(rows, list) and all('UniqueId' in x for x in rows), 'Invalid CAL FIRE year')
        ca.extend(rows)
    for i in range(0, len(dates), 8):
        days = dates[i:i+8]
        # Cover UTC day and 8 h on either side, including adjacent-day alternatives.
        spans = [(d-timedelta(days=1), d+timedelta(days=2)) for d in days]
        clauses = ["(FireDiscoveryDateTime >= TIMESTAMP '%s 16:00:00' AND "
                   "FireDiscoveryDateTime < TIMESTAMP '%s 08:00:00')" %
                   (d-timedelta(days=1), d+timedelta(days=1)) for d in days]
        url = SERVICE+'?'+urlencode(dict(
            where="POOState='US-CA' AND IncidentTypeCategory='WF' AND ("+' OR '.join(clauses)+')',
            f='json', outFields=FIELDS, returnGeometry='true', outSR='4326', orderByFields='OBJECTID'))
        data = snapshot(out, 'wf-'+sha(url.encode())[:16]+'.json', url, ledger, download)
        for row in validate(data, spans):
            require(federal.setdefault(row['OBJECTID'], row) == row, 'Conflicting WFIGS rows')
    return list(federal.values()), ca


def inventory(root, ledger):
    def load(file):
        raw = (root/file).read_bytes()
        ledger[file] = sha(raw)
        return json.loads(raw)
    training = [row for k in STAGES for row in load('烟羽专用训练/'+k+'.json')]
    tables = {k: load(k) for k in INPUTS}
    tables[EXTRA] = load(EXTRA+'/plan.json')['selected']
    known = {x['group'] for entries in tables.values() for x in entries
             if x.get('origin', 'hpwren') == 'hpwren' and x['group'][:8].isdigit()}
    return training, tables, known


def candidates(index, training, known):
    _, fires, resolved, audit, _ = index
    used = {x['group'][:8] for x in training}
    seen = {f for f in fires if set(fires[f]['sequences']) & known}
    matches = {f: row['truth']['irwin'] for f, row in resolved.items()
               if row['tier'] in ('confirmed', 'probable')}
    untrained = {f for f in matches if f in seen and f[:8] not in used}
    selected = sorted(f for f in untrained if audit[f]['corresponds'])
    return selected, matches, seen, untrained



def local(root, ledger, name):
    payload = (root/name).read_bytes()
    ledger[name] = sha(payload)
    return payload


def frames_from_catalog(html, expected):
    """Resolve aliases by the common clock of the whole archive, never by model responses."""
    offsets = defaultdict(dict)
    for link, shown in re.findall(r'<a href=([^>]+)>([^<]*\.jpg)</a>', html):
        filename = unquote(shown)
        require(re.fullmatch(r'\d{10}_[+-]\d{5}\.jpg', filename) and
                unquote(link) in (filename, filename+'+'), 'Untrusted exposure link')
        stamp, delta = int(filename[:10]), int(filename[11:-4])
        require(delta not in offsets[stamp], 'Duplicate archive entry')
        offsets[stamp][delta] = filename
    require(len(offsets) >= 3, 'Insufficient camera history')
    common = Counter(t-d for t, items in offsets.items() for d in items)
    require([k for k, n in common.items() if n == len(offsets)] == [expected],
            'Inconsistent archive origin')
    names = {}
    for stamp, values in offsets.items():
        delta = stamp-expected
        require(set(values) <= {delta, -delta}, 'Unrelated offset alias')
        names[stamp] = values[delta]
    return names, len(common) > 1


def load_checks(root, ledger, training, tables):
    history = [r for k in ('train', 'valid', 'timeline')
               for r in json.loads(local(root, ledger, f'烟羽专用训练/history/{k}.json'))]
    history.extend(dict(row[k], group=row['group']) for row in training
                   for k in ('current', 'reference') if row.get(k))
    split = {k: set(local(root, ledger, f'盲测/ustc-labels/{k}.txt').decode().split())
             for k in ('train', 'validation', 'test', 'night', 'black_and_white', 'mislabeled')}
    prior = {r['group']: r for r in json.loads(local(root, ledger, '事故核对/一手摄影/clock.json'))}
    links = {r['digest']: r['source'] for r in json.loads(local(root, ledger, UNSEEN+'/truth/links.json'))}
    raw = local(root, ledger, '待核原片-1218/sites.js').decode()
    stations = json.JSONDecoder().raw_decode(raw[raw.index('{'):])[0]
    catalog = defaultdict(list)
    for key in [*INPUTS[:4], INPUTS[-1]]:
        for row in tables[key]:
            catalog[row['group']].append((key, row))
    return dict(days={x['group'][:8] for x in history}, hashes={x['digest'] for x in history},
                instants={(x['group'].split('_')[-1], x['stamp']) for x in history},
                split=split, clocks=prior, links=links, stations=stations, catalog=catalog)


def verify_image(root, folder, row, seq, filename, links):
    group = seq['seq']
    stamp = int(filename[:10])
    offset = stamp-seq['t0']
    digest = row.get('sha256') or row['digest']
    require(re.fullmatch('[a-f0-9]{64}', digest), 'Missing original digest')
    url = BASE+group+'/'+filename.replace('+', '%2B')
    if folder == LIBRARY:
        expected = 'frames/'+group+'/'+filename
        require(row['onset'] == seq['t0'] and row['t'] == offset and
                row['view'] == seq['camera'] and row['origin'] == 'hpwren' and
                unquote(row['url']) == unquote(url), 'Wrong source or archive offset')
    elif folder == UNSEEN:
        expected = 'frames/'+digest+'.jpg'
        require(unquote(links[digest]) == unquote(url), 'Wrong dated archive source')
    else:
        require(folder == ADDED, 'Unexpected frame source')
        expected = 'originals/'+sha((group+'/'+filename).encode())+'.jpg'
    require(row['file'] == expected and row['group'] == group and
            row.get('timestamp', row.get('stamp')) == stamp, 'Exposure identity mismatch')
    file = root/folder/expected
    require(file.resolve().is_relative_to(root.resolve()), 'Unexpected image location')
    image = file.read_bytes()
    require(sha(image) == digest, 'Original image changed')
    with Image.open(BytesIO(image)) as im:
        require(im.format == 'JPEG' and 0 < im.width*im.height <= 24_000_000, 'Invalid image')
        im.load()
        size = list(im.size)
    return dict(stamp=stamp, t=offset, file=folder+'/'+expected, sha256=digest, source=url, size=size)


def series(root, seq, checks, ledger):
    group, zero, camera = seq['seq'], seq['t0'], seq['camera']
    require(group.endswith('_'+camera) and utc(zero).astimezone(ZONE).strftime('%Y%m%d') == group[:8],
            'Archive date or camera mismatch')
    entries = checks['catalog'][group]
    require(len({k for k, _ in entries}) == 1, 'Absent or overlapping campaign')
    key = entries[0][0]
    folder = str(Path(key).parent)
    catalog = folder+('/truth/' if folder == ADDED else '/catalog/')+group+'/index.html'
    html = local(root, ledger, catalog)
    names, aliases = frames_from_catalog(html.decode(), zero)
    require((min(names), max(names), len(names)) ==
            (seq['first_epoch'], seq['last_epoch'], seq['n_frames']), 'Changed source series')
    rows = [verify_image(root, folder, x, seq, names[x.get('timestamp', x.get('stamp'))], checks['links'])
            for _, x in entries]
    rows.sort(key=lambda x: x['stamp'])
    require(len(rows) >= 3 and rows[0]['t'] < 0 < rows[-1]['t'] and
            len({r['stamp'] for r in rows}) == len(rows), 'Incomplete archive window')
    clock = checks['clocks'].get(group)
    if clock:
        require(clock['onset'] == zero and clock['index_sha256'] == sha(html) and
                (clock['stamp'], clock['sha256']) in {(r['stamp'], r['sha256']) for r in rows},
                'Clock review does not cover this frame')
    split = sorted(k for k, groups in checks['split'].items() if group in groups)
    issues = []
    if group[:8] in checks['days'] or any(r['sha256'] in checks['hashes'] or
            (camera, r['stamp']) in checks['instants'] for r in rows):
        issues.append('prior_learning_exposure')
    if 'mislabeled' in split:
        issues.append('author_warning')
    if 'train' in split or 'validation' in split or folder == ADDED:
        issues.append('external_training_or_selection')
    if clock and clock['affected']:
        issues.append('image_clock_conflict')
    minute = [r['t'] for r in rows if 0 <= r['t'] <= 60]
    if not minute:
        issues.append('no_first_minute_sample')
    stations = [(site, value) for site, value in checks['stations'].items() if camera in value.get('cams', {})]
    lens = {}
    if len(stations) == 1:
        site, station = stations[0]
        cam = station['cams'][camera]
        lens = dict(site=site, latitude=station['lat'], longitude=station['long'],
                    azimuth_deg=cam.get('azimuth'), horizontal_view_deg=cam.get('horizontalView'),
                    match='published_view')
    return dict(group=group, camera=camera, lens=lens, zero=zero, catalog=catalog, aliases=aliases,
                split=key, archive_splits=split, clock=clock, issues=issues, first_minute=minute,
                frames=rows, max_gap_seconds=max(b['stamp']-a['stamp'] for a, b in zip(rows, rows[1:])))


def quarantine_duplicates(groups):
    occurrences = defaultdict(list)
    for g, item in groups.items():
        for r in item['frames']:
            occurrences[r['sha256']].append(g)
            occurrences[(item['camera'], r['stamp'])].append(g)
    for owners in occurrences.values():
        if len(owners) > 1:
            for g in set(owners):
                if 'duplicate_exposure' not in groups[g]['issues']:
                    groups[g]['issues'].append('duplicate_exposure')



def started(row):
    when = datetime.fromisoformat(row['Started'].replace('Z', '+00:00'))
    require(when.tzinfo is not None, 'Ambiguous CAL FIRE time')
    return int(when.timestamp())


def discovered(row):
    return row['FireDiscoveryDateTime']/1000


def location(row):
    return position(row['Latitude'], row['Longitude'])


def day(epoch):
    return utc(epoch).astimezone(ZONE).strftime('%Y%m%d')


def federal_point(row):
    return (position(row['InitialLatitude'], row['InitialLongitude']) or
            position(row['mapLatitude'], row['mapLongitude']))


def state_archive(root, selected, ledger):
    from scripts import fire_state_archive as frap

    rows = []
    for year in sorted({f[:4] for f in selected}):
        name = 'table'+year
        data = frap.source(root/'事故核对/州记录/原始记录', name, None, False)
        ledger['事故核对/州记录/原始记录/'+name+'.json'] = frap.HASHES[name]
        rows.extend(x['attributes'] for x in data['features'])
    return rows


def agency_keys(w, frap_rows):
    """The state perimeter table can share an agency key. A CAL FIRE web UUID is NOT IRWIN."""
    from scripts.fire_state_archive import incident_id, date_key

    key = incident_id(w['IrwinID'])
    require(key is not None, 'Missing federal identity')
    parts = (w['UniqueFireIdentifier'] or '').split('-')
    results, issues = [], []
    for r in frap_rows:
        uid = incident_id(r['IRWINID'])
        same_number = (len(parts) == 3 and parts[0] == str(r['YEAR_']) and
                       parts[1] == 'CA'+(r['UNIT_ID'] or '') and parts[2].isdigit() and
                       str(r['INC_NUM']).isdigit() and int(parts[2]) == int(r['INC_NUM']))
        if uid != key and not same_number:
            continue
        if uid is not None and uid != key:
            issues.append('state_id_conflict')
        if r['COMPLEX_NAME'] or r['COMPLEX_ID']:
            issues.append('state_complex')
        if canonical(r['FIRE_NAME']) != canonical(w['IncidentName']):
            issues.append('state_name_conflict')
        if not r['ALARM_DATE'] or date_key(r['ALARM_DATE']) != day(discovered(w)):
            issues.append('state_day_disagreement')
        results.append(dict(object_id=r['OBJECTID'], name=r['FIRE_NAME'], irwin=uid,
                            alarm_date=r['ALARM_DATE'], unit=r['UNIT_ID'], dispatch=r['INC_NUM'],
                            irwin_match=uid == key, number_match=same_number))
    if len(results) > 1:
        issues.append('multiple_state_rows')
    return results, issues


def match_agencies(fire, irwin, cal_ref, wf, ca, frap, zero):
    federal = [x for x in wf if x['IrwinID'] == irwin]
    state = [x for x in ca if x['UniqueId'] == cal_ref['uid']]
    issues = []
    if len(federal) != 1 or len(state) != 1:
        return dict(issues=['missing_or_duplicate_id'], federal=federal, calfire=state, archive=[])
    w, c = federal[0], state[0]
    dispatch = w['UniqueFireIdentifier']
    if not dispatch or sum(r['UniqueFireIdentifier'] == dispatch for r in wf) != 1:
        issues.append('invalid_or_repeated_dispatch')
    if w['IsValid'] != 1 or w['CpxID'] or w['IncidentTypeCategory'] != 'WF':
        issues.append('complex_or_invalid')
    name = canonical(w['IncidentName'])
    if not name or name != canonical(c['Name']):
        issues.append('registry_name_conflict')
    if not name or name != canonical(fire.split('_', 1)[1]):
        issues.append('archive_name_unconfirmed')
    if c['Name'].strip() != cal_ref['name'].strip() or started(c) != cal_ref['discovery_epoch']:
        issues.append('changed_public_entry')
    if day(discovered(w)) != fire[:8] or day(started(c)) != fire[:8]:
        issues.append('different_local_dates')
    if max(abs(discovered(w)-zero), abs(started(c)-zero)) > 7200:
        issues.append('outside_two_hours')
    other_ids = [row['IrwinID'] for row in wf if row['IsValid'] == 1 and
                 abs(discovered(row)-zero) <= 21600 and canonical(row['IncidentName']) == name
                 and row['IrwinID'] != irwin]
    other_pages = [row['UniqueId'] for row in ca if canonical(row['Name']) == name and
                   abs(started(row)-zero) <= 21600 and row['UniqueId'] != c['UniqueId']]
    if other_ids or other_pages:
        issues.append('same_name_within_six_hours')
    a, b = federal_point(w), location(c)
    km = distance_bearing(a, b)[0] if a and b else None
    if km is None or km > 5:
        issues.append('unresolved_agency_positions')
    linked, conflicts = agency_keys(w, frap)
    issues.extend(conflicts)
    return dict(federal=w, calfire={k: c[k] for k in (
        'Name', 'Started', 'Latitude', 'Longitude', 'UniqueId', 'County', 'Url')},
        archive=linked, issues=issues, other_irwin=sorted(other_ids), other_pages=sorted(other_pages),
        agency_distance_km=round(km, 3) if km is not None else None,
        agency_delta_seconds=started(c)-discovered(w))


def collision_review(collisions, wf, ca, ca_index, zero):
    """Keep both public records. Similar names here only explain a conflict, never resolve it."""
    if len(collisions) < 2:
        return {}
    pages = {name: ca_index[name]['best']['uid'] for name in collisions}
    offices = [r for r in ca if r['UniqueId'] in pages.values()]
    label = {canonical(x['Name']) for x in offices}
    nearby = [r for r in wf if r['IsValid'] == 1 and abs(discovered(r)-zero) <= 21600 and
              re.sub(r'\d+$', '', canonical(r['IncidentName']) or '') in label]
    return dict(archive_pages=pages, calfire=[{k: r[k] for k in ('UniqueId', 'Name', 'Started', 'Url')}
                                             for r in offices], alternatives=nearby)


def sightline(record, agency, wf):
    zero, lens = record['zero'], record['lens']
    w, c = agency['federal'], agency['calfire']
    if not isinstance(w, dict):
        return dict(issues=['missing_or_duplicate_id'])
    angle = geometry(lens, w)
    page = geometry(lens, dict(InitialLatitude=c['Latitude'], InitialLongitude=c['Longitude']))
    other = [v['IrwinID'] for v in wf if v['IsValid'] and abs(discovered(v)-zero) <= 7200 and
             v['IrwinID'] != w['IrwinID'] and geometry(lens, v)['within']]
    issues = []
    if not lens:
        issues.append('no_published_view')
    elif not (angle['within'] and page['within']) or angle['inconsistent']:
        issues.append('camera_position_conflict')
    if other:
        issues.append('other_incident_in_view')
    return dict(issues=issues, federal=angle, calfire=page, alternative_irwin=sorted(other),
                discovery_minus_zero=discovered(w)-zero, page_minus_zero=started(c)-zero)


def assess(fire, index, refs, groups, wf, ca, frap):
    _, fires, resolved, _, cal_index = index
    linked = [g for g in fires[fire]['sequences'] if g in groups]
    require(linked, 'No local camera')
    key = refs[fire]
    zero = fires[fire]['t0_median']
    claim = resolved[fire]
    agency = match_agencies(fire, key, cal_index[fire]['best'], wf, ca, frap, zero)
    issues = list(agency['issues'])
    if claim['tier'] != 'confirmed':
        issues.append('external_time_direction_only')
    if isinstance(agency['federal'], dict):
        w = agency['federal']
        if (w['IncidentName'] != claim['truth']['name'] or
                int(discovered(w)) != claim['truth']['discovery_epoch']):
            issues.append('changed_federal_entry')
    related = sorted(k for k, other in refs.items() if key == other)
    conflict = collision_review(related, wf, ca, cal_index, zero)
    if conflict:
        issues.append('external_id_collision')
    views = {}
    for g in linked:
        view = sightline(groups[g], agency, wf)
        views[g] = view
        issues.extend(view['issues'])
        issues.extend(groups[g]['issues'])
        if any(abs(view.get(k, 0)) > 7200 for k in ('discovery_minus_zero', 'page_minus_zero')):
            issues.append('view_clock_gap')
    # A shared agency key establishes the identity of the two register entries,
    # irrespective of whether this camera ever saw that fire.
    shared = (len(agency['archive']) == 1 and not set(issues).intersection(
        {'state_id_conflict', 'state_complex', 'complex_or_invalid', 'invalid_or_repeated_dispatch'}))
    quality = {'image_clock_conflict', 'external_training_or_selection', 'no_first_minute_sample',
               'prior_learning_exposure', 'duplicate_exposure', 'external_time_direction_only'}
    # Separate same-name competition from unrelated incidents inside the field of view.
    named = not (set(issues)-quality-{'other_incident_in_view'})
    unique = named and 'other_incident_in_view' not in issues
    clocks = abs(agency.get('agency_delta_seconds', 86400)) < 60
    isolated = not set(issues).intersection({'duplicate_exposure', 'prior_learning_exposure',
                                           'external_training_or_selection', 'author_warning'})
    sampled = all(groups[g]['first_minute'] for g in linked)
    clock_checked = all(groups[g]['clock'] and not groups[g]['clock']['affected'] for g in linked)
    return dict(fire_id=fire, irwin=key, external_tier=claim['tier'], registries=agency,
                collision=conflict, sightlines=views, issues=sorted(set(issues)),
                common_agency_key=shared, camera_name_alignment=named, unique_in_view=unique,
                clocks_within_minute=clocks, minute_sample=sampled, image_boundary_checked=clock_checked,
                no_known_training_overlap=isolated,
                replay_candidate=shared and unique and clocks and sampled and clock_checked and isolated,
                field_confirmed=False, independent_blind=False, first_smoke_truth=False)



def build(root, download=False):
    out = root/OUT
    sources, campaigns = {}, {}
    training, tables, known = inventory(root, campaigns)
    index = external(out, sources, download)
    seq, fires, _, _, _ = index
    selected, refs, seen, untrained = candidates(index, training, known)
    require(len(selected) == 48, 'Changed campaign selection')
    wf, ca = registries(out, fires, selected, sources, download)
    require(sha(encoded(sources)) == PUBLIC_SHA, 'Public snapshots differ from the pinned release')
    frap = state_archive(root, selected, campaigns)
    checks = load_checks(root, campaigns, training, tables)
    old = json.loads(local(root, campaigns, '事故核对/州记录/关联.json'))['rows']
    boundaries = {p['group']: p for p in old}
    selected_groups = sorted({g for f in selected for g in fires[f]['sequences'] if g in known})
    groups = {g: series(root, seq[g], checks, campaigns) for g in selected_groups}
    quarantine_duplicates(groups)
    items = [assess(f, index, refs, groups, wf, ca, frap) for f in selected]
    for item in items:
        earlier = [boundaries[g] for g in item['sightlines'] if g in boundaries]
        item['prior_perimeters'] = earlier
        # A reported point can lie outside a mapped perimeter. Preserve a verified
        # identity but do not silently turn it into spatial ground truth.
        item['perimeter_consistent'] = bool(earlier) and all(
            t['pair'] and t['pair']['inside'] and t['pair']['irwin'] == item['irwin'].strip('{}').lower()
            for t in earlier)
        item['perimeter_and_clocks'] = item['perimeter_consistent'] and item['replay_candidate']
    flags = ('common_agency_key', 'camera_name_alignment', 'unique_in_view', 'clocks_within_minute',
             'minute_sample', 'image_boundary_checked', 'no_known_training_overlap',
             'replay_candidate', 'perimeter_and_clocks', 'independent_blind', 'first_smoke_truth')
    totals = {k: sum(bool(x[k]) for x in items) for k in flags}
    totals.update(federal_rows=len(wf), agency_pages=len(ca), selected=len(items), series=len(groups),
                  frames=sum(len(r['frames']) for r in groups.values()),
                  distinct_irwin=len({r['irwin'] for r in items}),
                  ids_also_in_prior_check=sum(bool(r['prior_perimeters']) for r in items),
                  common_named=sum(r['common_agency_key'] and r['camera_name_alignment'] for r in items),
                  common_unique=sum(r['common_agency_key'] and r['unique_in_view'] for r in items))
    external_rows = [dict(fire=f, irwin=ident, tier=index[2][f]['tier'],
                          exact_local_sequence=f in seen, excluded_day=f in seen and f not in untrained,
                          index_corresponds=index[3][f]['corresponds'], selected=f in selected)
                     for f, ident in sorted(refs.items())]
    return dict(snapshot=VERSION, scope='archived_research_only', candidate_index=external_rows,
                public=sources, local=campaigns, series=groups, cases=items, totals=totals)



REPORT_SHA = '9c771e16029c25833c9164612ca394c1fc1cb25abb06950a2fd2e44ac2db07f9'
PAGE = '林火与历史画面核对.html'
REASONS = {
    'other_incident_in_view': '视野内另有火情', 'archive_name_unconfirmed': '影像名称未对上登记名',
    'external_time_direction_only': '外部索引仅据时空推测', 'registry_name_conflict': '两家机构名称不一致',
    'external_training_or_selection': '外部训练或选样用过', 'same_name_within_six_hours': '六小时内有同名火情',
    'camera_position_conflict': '位置与方向待核', 'image_clock_conflict': '机内钟与档案首分钟冲突',
    'unresolved_agency_positions': '两地相距过远或地点缺失', 'no_published_view': '缺少机位朝向',
    'outside_two_hours': '与登记时间相差两小时以上', 'view_clock_gap': '机位时间与登记时间不符',
    'state_day_disagreement': '州周界登记日期不同', 'state_name_conflict': '周界名称不同',
    'external_id_collision': '多个档案被分配同一编号', 'duplicate_exposure': '画面重复',
    'prior_learning_exposure': '本地训练或选样用过', 'no_first_minute_sample': '未拍到首分钟画面'
}


def clock(epoch):
    return utc(epoch).astimezone(ZONE).strftime('%Y-%m-%d %H:%M:%S')


def review_page(report):
    rows = report['cases']
    counts = report['totals']
    text = ["""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src 'self' file:">
<title>林火与历史画面核对</title><style>
body{background:#f3f6f4;color:#192f2c;font:16px/1.6 system-ui;margin:2% auto;padding:0 2%;max-width:1160px}
h1{font-size:1.48rem;margin-bottom:.2rem}p{margin:.42rem 0}small{color:#566563}
details{background:white;margin:12px auto;border:1px solid #c9d8d4;border-radius:10px;padding:14px}
summary,label{cursor:pointer}strong,a{color:#00634e}summary{font-weight:600}
span{display:inline-block;margin:2px 5px;padding:1px 6px;border-radius:5px;font-size:.88rem}
.ok{background:#def4ed;color:#075844}.hold{background:#fff1d7;color:#734308}
section{display:flex;overflow:auto;gap:8px;scroll-snap-type:x proximity}
section>a{min-width:min(340px,86%);scroll-snap-align:start;text-decoration:none}
img{width:100%;display:block}input{accent-color:#00634e}label{margin-right:12px}
#shared:checked~details:not(.shared),#linked:checked~details:not(.linked),
#check:checked~details:not(.check),#issue:checked~details:not(.issue){display:none}
</style><body><h1>林火与历史画面核对</h1>""",
            f"<p>{len(rows)} 起候选 · {counts['series']} 组画面 · {counts['frames']} 张原图</p>",
            "<p>时间按加州当地时间显示。秒数相对档案零点，点击画面查看原图。</p>"]
    for key, title in [('all', '全部'), ('shared', '机构同号'), ('linked', '同号且画面相符'),
                       ('check', '优先复查'), ('issue', '有冲突或待核项')]:
        text.append(f'<input type="radio" id="{key}" name="s" {"checked" if key=="all" else ""}>'
                    f'<label for="{key}">{title}</label>')
    ordered = sorted(rows, key=lambda i: (not i['perimeter_and_clocks'], not i['replay_candidate'],
                                          not i['common_agency_key'], not i['camera_name_alignment']))
    for item in ordered:
        linked = item['common_agency_key'] and item['camera_name_alignment']
        agency = item['registries']
        w, c = agency['federal'], agency['calfire']
        states = [('shared', item['common_agency_key']), ('linked', linked),
                  ('check', item['replay_candidate']), ('issue', not item['perimeter_and_clocks'])]
        css = ' '.join(name for name, show in states if show)
        text.append(f'<details class="{css}"><summary>{escape(w["IncidentName"])} · {day(discovered(w))} ')
        for flag, positive, negative in [
            ('common_agency_key', '机构同号', '共用编号待核'),
            ('camera_name_alignment', '画面相符', '画面归属待核'),
            ('no_known_training_overlap', '已查清单无交叉', '训练或选样交叉'),
            ('image_boundary_checked', '机内钟边界已核', '机内钟待核')
        ]:
            text.append(f'<span class="ok">{positive}</span>' if item[flag]
                        else f'<span class="hold">{negative}</span>')
        text.append('</summary>')
        text.append(f"<p>联邦登记　{escape(w['UniqueFireIdentifier'])} · {clock(discovered(w))} "
                    f"· {escape(str(federal_point(w)))}</p>")
        require(c['Url'].startswith('https://www.fire.ca.gov/incidents/'), 'Unexpected incident link')
        text.append(f"""<p>州消防局　<a rel="noreferrer" target="_blank" href="{escape(c['Url'])}">"""
                    f"{escape(c['Name'])}</a> · {clock(started(c))} · {escape(str(location(c)))}"
                    f" · 相差 {agency['agency_delta_seconds']:g} 秒</p>")
        if item['issues']:
            text.append('<p>'+' · '.join(REASONS[x] for x in item['issues'])+'</p>')
        if item['collision']:
            text.append('<p>待核对的机构记录　'+' / '.join(
                escape(x['IncidentName']+' · '+x['UniqueFireIdentifier'])
                for x in item['collision']['alternatives'])+'</p>')
        for p in item['prior_perimeters']:
            pair = p['pair']
            if pair and pair.get('edge_m') is not None:
                where = '内侧' if pair['inside'] else '外侧'
                text.append(f"<p>初报点在周界{where}，距边界约 {pair['edge_m']} 米</p>")
        for name in item['sightlines']:
            g = report['series'][name]
            text.append(f"<p><strong>{escape(g['camera'])}</strong> · 档案零点 {clock(g['zero'])}"
                        f" · 最长取样间隔 {g['max_gap_seconds']} 秒</p><section>")
            for row in g['frames']:
                source = '../'+escape(row['file'])
                stamp = f"{clock(row['stamp'])[-8:]}　{row['t']:+d} 秒"
                text.append(f'<a target="_blank" rel="noreferrer" href="{source}">'
                            f'<img loading="lazy" src="{source}" alt="{stamp}">{stamp}</a>')
            text.append('</section>')
        text.append('</details>')
    text.append('<small>历史复核 · 未核准首烟真值。Data courtesy of HPWREN, University of California San Diego. '
                '<a rel="noreferrer" href="https://www.hpwren.ucsd.edu/cc.html">CC BY-NC 4.0</a> · '
                'WFIGS · CAL FIRE · FRAP · Roy Harnish</small></body></html>')
    return '\n'.join(text).encode()


def publish(out, report, seal=False):
    body = encoded(report)
    require(sha(body) == REPORT_SHA, 'Changed replay evidence or conclusions')
    for name, content in [('verification.json', body), (PAGE, review_page(report))]:
        if seal:
            save(out/name, content)
        else:
            require((out/name).read_bytes() == content, 'Missing or modified output: '+name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--seal', action='store_true', help='Create immutable local outputs')
    parser.add_argument('--download', action='store_true', help='Retrieve missing registry files only')
    args = parser.parse_args()
    os.umask(0o077)
    out = args.root/OUT
    if args.seal or args.download:
        out.mkdir(exist_ok=True, mode=0o700)
    report = build(args.root, args.download)
    publish(out, report, args.seal)
    print(REPORT_SHA, report['totals'])


if __name__ == '__main__':
    main()

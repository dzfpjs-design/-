"""Historical wildfire screening only. No media, alerts or negative labels."""
import argparse
from datetime import date, datetime, time, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from scripts.fire_incident_source import SERVICE, FIELDS, validate
from scripts.fire_incident_links import MAP, distance_bearing, geometry, position
from scripts.fire_incident_map import extract
from scripts.fire_pair_data import freeze

PACIFIC = ZoneInfo('America/Los_Angeles')
# Inclusive three-hour blocks in camera-local time.
OBSERVATIONS = (
    ('hp-w', '20261020', 6, 6), ('bh-w', '20261110', 4, 4),
    ('rm-n', '20261012', 3, 3), ('pi-e', '20261117', 5, 5),
    ('bl-e', '20261124', 3, 4), ('rdmrc-n', '20261124', 3, 4),
    ('mg-w', '20261208', 5, 6), ('ihvy-n', '20261021', 1, 8),
    ('chino-n', '20261118', 1, 8), ('sedgwick-n', '20261209', 1, 8),
    ('signal-n', '20261210', 1, 8),
)
WINDOW = (date(2026, 10, 5), date(2026, 12, 13))
WHERE = ("POOState='US-CA' AND IncidentTypeCategory='WF' AND "
         "FireDiscoveryDateTime >= DATE '2026-10-05' AND FireDiscoveryDateTime < DATE '2026-12-13'")
QUERY = SERVICE + '?' + urlencode(dict(f='json', where=WHERE, outFields=FIELDS, returnGeometry='true',
                                        outSR='4326', orderByFields='OBJECTID'))
COUNT = SERVICE + '?' + urlencode(dict(f='json', where=WHERE, returnCountOnly='true'))


def interval(day, first, last):
    if not 1 <= first <= last <= 8:
        raise ValueError('Invalid archive interval')
    midnight = datetime.combine(datetime.strptime(day, '%Y%m%d').date(), time(), PACIFIC)
    return midnight + timedelta(hours=3*(first-1)), midnight + timedelta(hours=3*last)


def local(ms):
    if type(ms) not in (int, float):
        raise ValueError('Invalid discovery timestamp')
    return datetime.fromtimestamp(ms/1000, timezone.utc).astimezone(PACIFIC)


def classify(discovered, start, end):
    diff = (discovered.date() - start.date()).days
    if not -7 <= diff <= 1:
        return None
    if diff < 0:
        return 'previous_week'
    if diff:
        return 'next_day'
    return 'before' if discovered < start else 'during' if discovered < end else 'after'


def measure(camera, event):
    """Initial reported point first, retaining mapped-point disagreements."""
    if (camera['match'] != 'published_view' or not position(camera['latitude'], camera['longitude'])
            or not 0 <= camera['azimuth_deg'] < 360 or not 0 < camera['horizontal_view_deg'] <= 180):
        raise ValueError('Missing station metadata')
    result = geometry(camera, event)
    loc = (camera['latitude'], camera['longitude'])
    mapped = position(event.get('mapLatitude'), event.get('mapLongitude'))
    origin = position(event.get('InitialLatitude'), event.get('InitialLongitude'))
    chosen = origin or mapped
    if not chosen:
        return dict(result, bearing=None, mapped=None, candidate=False)
    _, bearing = distance_bearing(loc, chosen)
    alt = geometry(camera, dict(event, InitialLatitude=None, InitialLongitude=None)) if mapped else None
    return dict(result, bearing=round(bearing, 2), mapped=alt,
                candidate=bool(result['within'] or (alt and alt['within'])))


def screen(camera, events, day, first, last):
    start, end = interval(day, first, last)
    records = []
    for r in events:
        if r['IsValid'] != 1:
            continue
        discovered = local(r['FireDiscoveryDateTime'])
        phase = classify(discovered, start, end)
        if phase is None:
            continue
        found = measure(camera, r)
        out = local(r['FireOutDateTime']) if r['FireOutDateTime'] is not None else None
        chronology = out is None or out >= discovered
        prior_end = bool(chronology and out and out < start)
        records.append(dict(id=r['IrwinID'], name=r['IncidentName'], phase=phase,
            discovered=discovered.isoformat(), reported_out=out.isoformat() if out else None,
            ended_before=prior_end, chronology_conflict=not chronology, **found,
            review=found['candidate'] and discovered < end and not prior_end))
    records.sort(key=lambda r: (r['distance_km'] is None, r['distance_km'], r['id']))
    return dict(start=start.isoformat(), end_exclusive=end.isoformat(), camera=camera,
                review_count=sum(r['review'] for r in records), records=records)


def fetch(url):
    if url not in (MAP, COUNT, QUERY, *CONTEXT_URLS.values()):
        raise ValueError('Not an archive metadata endpoint')
    return subprocess.run(['curl', '--fail', '--silent', '--show-error', '--retry', '2',
        '--max-filesize', '4000000', '--max-time', '30', url], check=True, capture_output=True).stdout


def check_events(payload, expected):
    rows = validate(payload, [WINDOW])
    if (len(rows) != expected or not rows or len({r['OBJECTID'] for r in rows}) != expected
            or any(not r['IrwinID'] for r in rows)
            or len({r['IrwinID'].strip('{}').casefold() for r in rows}) != expected):
        raise ValueError('Incomplete or repeated jurisdiction snapshot')
    return rows


def collect():
    cams = [dict(view=c + '-mobo-c') for c, *_ in OBSERVATIONS]
    raw = fetch(MAP)
    listing = extract(raw.decode(), cams)
    sites = json.JSONDecoder().raw_decode(raw.decode().split('sites =', 1)[1].lstrip())[0]
    for key, entry in listing['by_view'].items():
        station, = [s for s in sites if key in sites[s]['cams']]
        entry.update(station=station, name=sites[station]['name'])
    count = json.loads(fetch(COUNT))['count']
    response = json.loads(fetch(QUERY))
    check_events(response, count)
    return dict(time=datetime.now(timezone.utc).isoformat(), query=QUERY, count_url=COUNT, count=count,
                camera_source=MAP, site_sha=sha256(raw).hexdigest(), cameras=listing['by_view'],
                response=response)


CONTEXT_FIELDS = FIELDS + (',DiscoveryAcres,FinalAcres,FireCause,FireCauseGeneral,FireCauseSpecific,'
    'InitialResponseDateTime,ContainmentDateTime,ControlDateTime,PercentContained,'
    'POOJurisdictionalAgency,POOProtectingAgency,POOProtectingUnit,CreatedOnDateTime_dt,ModifiedOnDateTime_dt')
CONTEXT_FILTERS = {
    'in_slot': 'OBJECTID IN (609249,609258,609277,609299,609305,609333)',
    'names': "POOState='US-CA' AND IncidentName='BLACK' AND FireDiscoveryDateTime>=DATE '2026-01-01' "
             "AND FireDiscoveryDateTime<DATE '2026-12-18'",
    'county': "POOState='US-CA' AND POOCounty='San Diego' AND FireDiscoveryDateTime>=DATE '2026-12-01' "
              "AND FireDiscoveryDateTime<DATE '2026-12-11'",
}
CONTEXT_URLS = {k: SERVICE + '?' + urlencode(dict(f='json', where=v, outFields=CONTEXT_FIELDS,
                returnGeometry='false', orderByFields='OBJECTID')) for k, v in CONTEXT_FILTERS.items()}
DETAIL_CAMERAS = ('bm-s-mobo-c', 'mg-w-mobo-c', 'bi-s-mobo-c', 'vo-w-mobo-c', 'wlfd-e-mobo-c')


def collect_context():
    responses = {}
    for k, url in CONTEXT_URLS.items():
        raw = json.loads(fetch(url))
        if raw.get('exceededTransferLimit') or not raw.get('features'):
            raise ValueError('Truncated context result')
        responses[k] = [item['attributes'] for item in raw['features']]
    raw = fetch(MAP)
    index = extract(raw.decode(), [dict(view=v) for v in DETAIL_CAMERAS])
    return dict(queries=CONTEXT_URLS, records=responses, site_sha=sha256(raw).hexdigest(),
                cameras=index['by_view'], fetched=datetime.now(timezone.utc).isoformat())


def details(data, events, results):
    if data['queries'] != CONTEXT_URLS:
        raise ValueError('Changed context query')
    reported = data['records']['in_slot']
    expected = {r['id'] for v in results.values() for r in v['records']
                if r['phase'] == 'during' and r['review']}
    if {r['IrwinID'] for r in reported} != expected or len(reported) != len(expected):
        raise ValueError('Inconsistent incident context')
    lookup = {r['IrwinID']: r for r in events}
    for r in reported:
        if any(lookup[r['IrwinID']][k] != r[k] for k in FIELDS.split(',')):
            raise ValueError('Different source revisions')
    target, = [r for r in reported if r['UniqueFireIdentifier'] == '2026-CACNF-003848']
    for kind in ('county', 'names'):
        if sum(x['IrwinID'] == target['IrwinID'] for x in data['records'][kind]) != 1:
            raise ValueError('Inconsistent county or name')
    return dict(times=[dict(id=r['UniqueFireIdentifier'], discovered=local(r['FireDiscoveryDateTime']).isoformat(),
                created=local(r['CreatedOnDateTime_dt']).isoformat(),
                modified=local(r['ModifiedOnDateTime_dt']).isoformat()) for r in reported],
                cameras={v: measure(data['cameras'][v], lookup[target['IrwinID']]) for v in DETAIL_CAMERAS})


def run(root, download=False, context=False):
    dest = root / '季节值守/历史事件'
    dest.mkdir(mode=0o700, parents=True, exist_ok=True)
    cached = dest / 'sources.json'
    if download and not cached.exists():
        freeze(cached, collect())
    raw = cached.read_bytes()
    pin = sha256(raw).hexdigest()
    data = json.loads(raw)
    if (data['query'], data['count_url'], data['camera_source']) != (QUERY, COUNT, MAP):
        raise ValueError('Unexpected metadata provenance')
    events = check_events(data['response'], data['count'])
    results = {}
    for camera, day, first, last in OBSERVATIONS:
        label = camera + '-mobo-c'
        results[label] = screen(data['cameras'][label], events, day, first, last)
    freeze(dest / 'screen.json', dict(source=pin, field_evidence=False,
        no_fire_labels=False, observations=results))
    if context:
        extra = dest / 'context.json'
        if download and not extra.exists():
            freeze(extra, collect_context())
        snapshot = json.loads(extra.read_bytes())
        if snapshot['site_sha'] != data['site_sha']:
            raise ValueError('Different camera revision')
        freeze(dest / 'details.json', details(snapshot, events, results))
    print(pin, len(events), len(results), sum(x['review_count'] for x in results.values()))


if __name__ == '__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--download', action='store_true')
    parser.add_argument('--context', action='store_true')
    args = parser.parse_args()
    run(args.root.resolve(), args.download, args.context)

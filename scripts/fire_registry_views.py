"""Reconstruct the historical camera views from registry, orientation and clock metadata only."""
from collections import Counter
from pathlib import Path

from scripts import fire_archive_groups as archive
from scripts import fire_boundary_archive as boundary
from scripts import fire_boundary_review as review
from scripts import fire_incident_units as units
from scripts.fire_blind_infer import check, digest
from scripts.fire_cohort_land import updates
from scripts.fire_second_angles import supplemental_views


def _check_snapshots(original, revised):
    # A later map point does not replace a missing initial coordinate.
    seen = set()
    for key, old in original.items():
        uid = units.canonical(key)
        check(uid not in seen and uid in revised, 'Missing or duplicate registry identity')
        seen.add(uid)
        new = revised[uid]
        check(uid == units.canonical(old['IrwinID']) == units.canonical(new['IrwinID'])
              and old['UniqueFireIdentifier'] == new['UniqueFireIdentifier']
              and old['FireDiscoveryDateTime'] == new['FireDiscoveryDateTime']
              and old['InitialLatitude'] == new['InitialLatitude']
              and old['InitialLongitude'] == new['InitialLongitude'], 'Registry identity changed')


def _view(kind, event, block, epochs, clip, context):
    uid = units.canonical(event['irwin'])
    other = sorted(units.canonical(v['id']) for v in context['other'])
    unplaced = sorted(units.canonical(v) for v in context['unplaced'])
    check(len({uid, *other, *unplaced}) == 1 + len(other) + len(unplaced),
          'Duplicate or self-competing registration')
    check(len(epochs) == (60 if kind == 'boundary' else 180)
          and all(type(t) is int for t in epochs) and sorted(set(epochs)) == epochs
          and type(event['reported']) is int and epochs[0] <= event['reported'] <= epochs[-1],
          'Invalid camera timeline')
    check(-90 <= event['station_lat'] <= 90 and -180 <= event['station_lon'] <= 180
          and 0 <= event['center_deg'] < 360 and 0 < event['hfov'] <= 360, 'Invalid camera geometry')
    return dict(kind=kind, uid=uid, block=block, camera=units.camera(event['instrument']),
                station_lat=event['station_lat'], station_lon=event['station_lon'],
                center_deg=event['center_deg'], hfov=event['hfov'], reported=event['reported'],
                epochs=epochs, clip=units.pin(clip), other=other, unplaced=unplaced)


def _bind_clips(root, windows):
    """Map 64 search windows to 60 captures. Keep each registration's own clock."""
    by_id = {w['uid']: w for w in windows}
    check(len(by_id) == len(windows) == 64)
    bindings, identities = {}, []
    for item, capture in review.windows(root, verify_bytes=False):
        check(tuple(item['epochs']) == capture.epochs, 'Changed cross-file clock')
        identities.append(capture.digest)
        clocks = set()
        for uid in item['ids']:
            check(uid in by_id and uid not in bindings and by_id[uid]['block'] == item['block'],
                  'Incorrect cross-file membership')
            clocks.update(by_id[uid]['epochs'])
            bindings[uid] = (item['camera'], capture.digest)
        check(sorted(clocks) == item['epochs'], 'Unbound registration clock')
    check(bindings.keys() == by_id.keys() and len(identities) == len(set(identities)) == 60
          and digest([review.INVENTORY, identities]) == review.BINDING, 'Changed cross-file inputs')
    return bindings


def _keys(row):
    ids = {row['uid'], *row['other'], *row['unplaced']}
    return {('fire', x) for x in ids} | {('day', row['camera'], units.utc_day(t)) for t in row['epochs']}


def views(root: Path) -> list[dict]:
    """Return one row per direction and registration, never one independent fire per row."""
    root = Path(root)
    original = archive.registry(root/'新火情留出-1221', root/'新火情补充-1222')
    revised = {k: f['attributes'] for k, f in updates(root/'独立事件与封存推理-0218/发现与结案').items()}
    check(len(original) == 1700 and len(revised) == 1733)
    _check_snapshots(original, revised)
    pack = units.locked(root/'林区远景细节-1222/同视场分组/holdout.json', units.HOLDOUT)
    captures = units.capture_index(root)
    initial, extras = supplemental_views(root, pack, original)
    inventory = units.locked(root/review.FOLDER/'inventory.json', review.INVENTORY)
    plan = units.locked(root/review.FOLDER/'plan.json', boundary.PLAN)
    blocks = inventory['prior_blocks']
    rows, prior, current = [], {}, {}
    for event in pack['events']:
        key, clip = event['irwin'], event['sha256']
        capture, uid = captures[clip], units.canonical(key)
        check(uid in blocks and uid not in prior and capture['identity'] == uid
              and capture['dispatch'] == event['official_id']
              and capture['station'] == units.camera(event['instrument'])
              and capture['block'] == pack['blocks'][key], 'Changed original capture')
        epochs = capture['epochs']
        nearby = archive.context(event, epochs, original)
        check(nearby == pack['contexts'][key], 'Changed original competitors')
        row = _view('prior', event, blocks[uid], epochs, clip, nearby)
        prior[uid] = dict(event, irwin=uid, keys=_keys(row) | {('prior', initial[key])})
        rows.append(row)
    check(prior.keys() == blocks.keys() and len(prior) == 113)
    for event, epochs, clip, nearby in extras:
        uid = units.canonical(event['irwin'])
        row = _view('extra', event, blocks[uid], epochs, clip, nearby)
        check(prior[uid]['sha256'] == event['sha256'] and prior[uid]['reported'] == row['reported'])
        prior[uid]['keys'].update(_keys(row))
        rows.append(row)
    check(len(rows) == len({r['clip'] for r in rows}) == 126)

    bindings = _bind_clips(root, inventory['windows'])
    planned = {record['uid']: record for record in plan['rows']}
    for window in inventory['windows']:
        uid, epochs = window['uid'], window['epochs']
        record = planned[uid]
        view, point = record['view'], record['point']
        camera, clip = bindings[uid]
        check(camera == view['camera'] and uid not in prior and uid == units.canonical(uid),
              'Changed cross-file target')
        event = dict(irwin=uid, day=record['day'], reported=record['reported'], station=view['station'],
                     official_id=record['number'], **point, station_lat=view['lat'], station_lon=view['lon'],
                     distance_km=view['km'], bearing=archive.bearing(view, point), instrument=camera,
                     center_deg=view['azimuth'], hfov=view['hfov'])
        nearby = archive.context(event, epochs, revised)
        check(nearby == window['context'], 'Changed cross-file competitors')
        row = _view('boundary', event, window['block'], epochs, clip, nearby)
        current[uid] = dict(event, keys=_keys(row))
        rows.append(row)
    joined = boundary.grouped(current, prior)
    check(len(joined) == 177 and len(set(joined.values())) == 39
          and all(joined[r['uid']] == r['block'] for r in rows), 'Changed joint groups')
    check(len(rows) == 190 and Counter(Counter(r['clip'] for r in rows).values()) == {1: 182, 2: 4},
          'Changed capture multiplicity')
    return rows

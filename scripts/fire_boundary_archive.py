"""New HPWREN historical research windows. No access to original reviews or predictions."""
from collections import Counter
from datetime import datetime
import json
from pathlib import Path
import re

from scripts.fire_archive_clips import ZONE, read
from scripts.fire_blind_infer import check, digest, freeze
from scripts.fire_blind_server import private_folder

FIRST = 'a0b898f3bf2c7d02b6e5ec291a70520f3028676fac782c2b764a7a2251fa8e12'
SECOND = '9c64eadbe13b6ae1216dddb77e9c7547e0b2884483ffa8dc95911058e3e896c3'
STEM = r'(2026[01][0-9][0-3][0-9])_([a-zA-Z0-9]+-[nesw]-mobo-c)_Q([1-8])'
OFFLINE = dict(acceptance=False, field_evidence=False, training=False, independent_fires=None)


def parts(station, reported):
    """Minute slots -30 through +29, using the reporting minute for selection only."""
    local = datetime.fromtimestamp(reported, ZONE)
    day = local.strftime('%Y%m%d')
    check('20260923' <= day <= '20261220' and day != '20261101' and 6 <= local.hour < 19)
    base = local.hour*60 + local.minute
    slots = {}
    for minute in range(base-30, base+30):
        block, index = divmod(minute, 180)
        stem = f'{day}_{station}_Q{block+1}'
        check(re.fullmatch(STEM, stem))
        slots.setdefault(stem, []).append(index)
    return [dict(stem=k, start=v[0], stop=v[-1]+1) for k,v in slots.items()]


def make_plan(root):
    from scripts import fire_incident_units as units, fire_opened_crosscheck as opened
    from scripts.fire_archive_groups import distance, bearing
    from scripts.fire_cohort_land import updates
    from scripts.fire_relief_views import SITES, CAMERA
    from scripts.fire_second_angles import dependency_index

    first = root/'新火情留出-1221'
    plans = [json.loads(read(first/'plan.json', FIRST)),
             json.loads(read(root/'新火情补充-1222/plan.json', SECOND))]
    sites = json.loads(read(first/'sites.js', SITES).decode().split('=',1)[1].strip().rstrip(';'))
    records = updates(root/'独立事件与封存推理-0218/发现与结案')
    old = units.locked(root/'林区远景细节-1222/同视场分组/holdout.json', units.HOLDOUT)['events']
    parents, extras = dependency_index(root)
    opened_ids, _, opened_days = opened.opened(root)
    blocked = set(opened_ids)
    skip_stems = set()
    numbers = Counter(f['attributes']['UniqueFireIdentifier'] for f in records.values())
    old_days = {row['day'] for row in old}
    for plan in plans:
        for item in plan['choices']:
            blocked.add(units.canonical(item['irwin']))
            skip_stems.add(item['stem'])
    for row in parents.values():
        blocked.update({row['identity']} | row['others'] | row['unplaced'])
    unavailable = set(opened_days)
    for _,_,days in extras:
        unavailable.update(days)
    for source, row in units.capture_index(root).items():
        unavailable.update((parents[source]['station'], units.utc_day(t)) for t in row['epochs'])

    rows, skipped = [], Counter()
    for uid, feature in sorted(records.items()):
        x = feature['attributes']
        when = x['FireDiscoveryDateTime']//1000
        t = datetime.fromtimestamp(when, ZONE)
        day = t.strftime('%Y%m%d')
        point = dict(lat=x['InitialLatitude'], lon=x['InitialLongitude'])
        number = x['UniqueFireIdentifier']
        if not (x['IsValid'] and not x['IsQuarantined'] and not x['CpxID'] and
                not x['IsCpxChild'] and number and numbers[number] == 1 and all(point.values())):
            skipped['identity'] += 1
            continue
        if uid in blocked or day in plans[0]['excluded']:
            skipped['prior'] += 1
            continue
        if not ('20260923' <= day <= '20261220' and 6 <= t.hour < 19):
            skipped['time'] += 1
            continue
        if any(abs(when-p['reported']) <= 604800 and
               (distance(p,point) <= 5 or abs(when-p['reported']) <= 43200 and distance(p,point) <= 25)
               for p in old):
            skipped['near_prior'] += 1
            continue
        angles = []
        for name, station in sites.items():
            camera = dict(lat=station['lat'], lon=station['long'])
            km = distance(camera, point)
            if not 1 <= km <= 55 or (km > 25 and day in old_days and (x['IncidentSize'] or 0) < 1):
                continue
            az = bearing(camera, point)
            for code, meta in station.get('cams',{}).items():
                if (not re.fullmatch(CAMERA, code) or meta.get('active') != 'y'
                        or meta.get('owner') != 'hpwren'):
                    continue
                margin = meta['horizontalView']/2 - abs((az-meta['azimuth']+180)%360-180)
                if margin < 6 or any((code.casefold(), units.utc_day(when+delta)) in unavailable
                                     for delta in (-1860, 0, 1860)):
                    continue
                spans = parts(code, when)
                if any(p['stem'] in skip_stems for p in spans):
                    continue
                angles.append((km, code, dict(camera=code, station=name, lat=camera['lat'],
                    lon=camera['lon'], km=round(km,3), azimuth=meta['azimuth'], hfov=meta['horizontalView'],
                    margin=round(margin,3), parts=spans)))
        if not angles:
            skipped['no_view'] += 1
            continue
        view = min(angles)[2]
        rows.append(dict(uid=uid, number=number, day=day, reported=when, point=point, view=view,
                         size=x['IncidentSize'], same_day_as_prior=day in old_days))
    check(len(rows) + sum(skipped.values()) == 1733 and rows)
    return dict(rows=rows, exclusions=dict(skipped), prior=units.HOLDOUT, **OFFLINE)


def plan(root, target):
    private_folder(target)
    data = make_plan(root)
    print(freeze(target/'plan.json', data), len(data['rows']), len({part['stem']
          for row in data['rows'] for part in row['view']['parts']}))


PLAN = '5c7101a64cfbce32369b6d4bbf849ee6c3fdc52d5f994fab431e34d4922eabc6'


def sources(data):
    return sorted({p['stem'] for row in data['rows'] for p in row['view']['parts']})


def times(stem, raw, *, full=True):
    day, _, q = re.fullmatch(STEM, stem).groups()
    lines = raw.decode('ascii').splitlines()
    check(0 < len(lines) <= 180 and all(re.fullmatch(r'[0-9]{10}\.jpg', s) for s in lines), 'count')
    epochs = [int(s[:-4]) for s in lines]
    check(epochs == sorted(set(epochs)) and (not full or len(lines) == 180), 'order')
    for i, stamp in enumerate(epochs):
        t = datetime.fromtimestamp(stamp, ZONE)
        check(t.strftime('%Y%m%d') == day and t.hour//3+1 == int(q), 'date')
        check(not full or (t.hour%3)*60+t.minute == i, 'minute')
    return epochs


def locate(part, stamps):
    """Use the actual frame list, not a nominal index, even when a gap precedes the window."""
    wanted = list(range(part['start'], part['stop']))
    indices, minutes = [], []
    for i, stamp in enumerate(stamps):
        local = datetime.fromtimestamp(stamp, ZONE)
        minute = local.hour % 3 * 60 + local.minute
        if minute in wanted:
            indices.append(i)
            minutes.append(minute)
    if minutes != wanted or not indices:
        return None
    check(indices == list(range(indices[0], indices[-1]+1)))
    return indices[0], indices[-1]+1


def receipt_for(target, stem, *, recovery=False):
    return target/(stem+('.window.json' if recovery else '.json'))


def validated(target, stem, *, recovery=False):
    path = receipt_for(target, stem, recovery=recovery)
    check(not path.is_symlink())
    result = json.loads(path.read_bytes())
    check(set(result) == {'stem', 'files', 'status'} and result['stem'] == stem)
    status = result['status']
    required = {'complete': {'txt','mp4'}, 'clock_rejected': {'txt'}}
    for code in (403,404,410):
        required['txt_'+str(code)] = set()
        required['mp4_'+str(code)] = {'txt'}
    check(set(result['files']) == required.get(status))
    for kind, pin in result['files'].items():
        source = target/(stem+'.'+kind)
        check(not source.is_symlink())
        raw = read(source, pin)
        if kind == 'mp4':
            _, camera, q = re.fullmatch(STEM,stem).groups()
            check(raw[4:8] == b'ftyp' and f'HPWREN {camera} Q{q}'.encode() in raw[-20480:])
    return result


def fetch_part(target, stem, *, recovery=False):
    import hashlib
    import os
    import subprocess
    import tempfile

    from scripts.fire_archive_clips import decode

    day, camera, q = re.fullmatch(STEM, stem).groups()
    base = f'https://cdn.hpwren.ucsd.edu/hpwren-cameras/{camera}/2026/{day}/'
    receipt = receipt_for(target, stem, recovery=recovery)
    if receipt.exists():
        return validated(target, stem, recovery=recovery)
    result = dict(stem=stem, files={}, status='complete')

    def finish(status):
        result.update(status=status)
        freeze(receipt, result)
        return validated(target, stem, recovery=recovery)

    for kind, name, limit in [('txt', stem+'.txt', 16384), ('mp4', f'Q{q}.mp4', 256*1024*1024)]:
        path = target/(stem+'.'+kind)
        check(not path.is_symlink())
        if not path.exists():
            with tempfile.NamedTemporaryFile(dir=target) as f:
                command = ['curl','-q','--silent','--show-error','--fail','--proto','=https',
                           '--connect-timeout','12','--max-time','140','--max-filesize',str(limit),
                           '-o',f.name,'-w','%{http_code}',base+name]
                p = subprocess.run(command, capture_output=True, timeout=150)
                if p.stdout in (b'403', b'404', b'410'):
                    return finish(kind+'_'+p.stdout.decode())
                if p.returncode or p.stdout != b'200':
                    raise OSError(f'{kind}: HTTP {p.stdout[:3]!r}, curl {p.returncode}')
                check(0 < os.fstat(f.fileno()).st_size <= limit)
                os.fsync(f.fileno())
                os.link(f.name, path)
        with path.open('rb') as f:
            result['files'][kind] = hashlib.file_digest(f, 'sha256').hexdigest()
        if kind == 'txt':
            try:
                stamps = times(stem, path.read_bytes(), full=not recovery)
            except ValueError:
                return finish('clock_rejected')
        else:
            decode(path, expected_frames=len(stamps))
    return finish('complete')


def fetch(target):
    from concurrent.futures import ThreadPoolExecutor, as_completed
    private_folder(target)
    steps = sources(json.loads(read(target/'plan.json', PLAN)))
    failures = 0
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = {pool.submit(fetch_part, target, k): k for k in steps}
        for i, future in enumerate(as_completed(futures),1):
            try:
                label = future.result()['status']
            except Exception as exc:
                failures += 1
                label = f'{type(exc).__name__} {str(exc)[:68]}'
            print(i, futures[future], label, flush=True)
    check(not failures, f'{failures} transfers or decodes pending')


def recover(target):
    private_folder(target)
    data = json.loads(read(target/'plan.json', PLAN))
    for stem in sources(data):
        initial = json.loads(receipt_for(target, stem).read_bytes())
        if initial['status'] != 'clock_rejected':
            continue
        initial = validated(target, stem)
        raw = read(target/(stem+'.txt'), initial['files']['txt'])
        try:
            stamps = times(stem, raw, full=False)
        except ValueError:
            continue
        if any(locate(p, stamps) for x in data['rows'] for p in x['view']['parts'] if p['stem']==stem):
            print(stem, fetch_part(target, stem, recovery=True)['status'], flush=True)


def media_inventory(target, data, blocked_media, *, include_recovery=True):
    from scripts.fire_blind_archive import Clip
    refs, clips, recovered = {}, {}, {}
    seen = set(blocked_media)
    for stem in sources(data):
        ref = validated(target, stem)
        refs[stem] = ref
        recovery = receipt_for(target, stem, recovery=True)
        if include_recovery and recovery.exists():
            check(ref['status'] == 'clock_rejected')
            extra = validated(target, stem, recovery=True)
            check(extra['files']['txt'] == ref['files']['txt'])
            recovered[stem] = ref
            refs[stem] = ref = extra
        if ref['status'] != 'complete':
            continue
        pins = ref['files']
        epochs = times(stem, read(target/(stem+'.txt'), pins['txt']), full=stem not in recovered)
        check(pins['mp4'] not in seen, 'Reused media')
        seen.add(pins['mp4'])
        clips[stem] = Clip(target/(stem+'.mp4'), pins['mp4'], tuple(epochs))
    return refs, clips, recovered


def select(row, clips):
    """Select without losing the native clock at a file boundary."""
    view = row['view']
    check(view['parts'] == parts(view['camera'], row['reported']))
    selected, epochs = [], []
    for part in view['parts']:
        stem = part['stem']
        if stem not in clips:
            return None
        clip = clips[stem]
        interval = locate(part, clip.epochs)
        if interval is None:
            return None
        first, stop = interval
        selected.append(dict(stem=stem, start=first, stop=stop, sha256=clip.digest))
        epochs.extend(clip.epochs[first:stop])
    check(len(epochs) == 60 and [t//60-row['reported']//60 for t in epochs] == list(range(-30,30)))
    return dict(parts=selected, epochs=epochs, source=digest([selected,epochs]))


def opened_dates(root):
    from scripts import fire_raw_day
    inventory = fire_raw_day.independent(root, [])
    check(digest(inventory) == fire_raw_day.INVENTORY)
    days = {fire_raw_day.DATE}
    for path in inventory['sources']:
        if path.endswith('.txt'):
            days.add(Path(path).parent.name[:8])
        else:
            raw = json.loads((root/path).read_bytes())
            for v in raw if isinstance(raw,list) else raw['frames']:
                days.add(datetime.fromtimestamp(v['stamp'],ZONE).strftime('%Y%m%d'))
    return days


def grouped(candidates, prior):
    """Preserve every prior block and join across days, alternative views and common fires."""
    from scripts.fire_archive_groups import conflicts, groups
    rows = list(prior.values()) + list(candidates.values())
    edges, seen = conflicts(rows), {}
    for row in rows:
        for item in row['keys']:
            owner = seen.setdefault(item, row['irwin'])
            if owner != row['irwin']:
                edges.append(dict(left=owner, right=row['irwin']))
    return groups(rows, edges)


def catalogue(root, target):
    from scripts import fire_incident_units as units, fire_opened_crosscheck as opened
    from scripts.fire_archive_groups import bearing, context
    from scripts.fire_cohort_land import updates
    from scripts.fire_second_angles import dependency_index

    private_folder(target)
    data = json.loads(read(target/'plan.json', PLAN))
    check(data == make_plan(root), 'Source selection changed')
    parents, extras = dependency_index(root)
    used_ids, old_hashes, used_days = opened.opened(root)
    old_hashes.update(parents)
    old_hashes.update(h for _,h,_ in extras)
    refs, clips, recovered = media_inventory(target, data, old_hashes)
    prior, current = {}, {}
    pack = units.locked(root/'林区远景细节-1222/同视场分组/holdout.json', units.HOLDOUT)
    registry = {i:v['attributes'] for i,v in updates(root/'独立事件与封存推理-0218/发现与结案').items()}
    original = units.capture_index(root)
    for row in pack['events']:
        src = row['sha256']
        parent = parents[src]
        uid = parent['identity']
        keys = {('prior',parent['block'])}
        keys.update(('fire',i) for i in {uid} | parent['others'] | parent['unplaced'])
        keys.update(('day',parent['station'],units.utc_day(t)) for t in original[src]['epochs'])
        for source, _, days in extras:
            if source == src:
                keys.update(('day',*s) for s in days)
        prior[uid] = dict(row, irwin=uid, keys=keys)
    rejected, windows, touches = {}, [], set()
    days = opened_dates(root)
    for row in data['rows']:
        uid, view = row['uid'], row['view']
        check(uid not in prior and uid not in current and row['day'] not in days)
        window = select(row, clips)
        if not window:
            rejected[uid] = [refs[p['stem']]['status'] for p in view['parts']]
            continue
        event = dict(irwin=uid, day=row['day'], reported=row['reported'], station=view['station'],
                     official_id=row['number'], **row['point'], station_lat=view['lat'],
                     station_lon=view['lon'], distance_km=view['km'], bearing=bearing(view,row['point']),
                     center_deg=view['azimuth'], hfov=view['hfov'])
        nearby = context(event,window['epochs'],registry)
        identities = {uid, *nearby['unplaced'], *(v['id'] for v in nearby['other'])}
        exposures = {(view['camera'].casefold(), units.utc_day(t)) for t in window['epochs']}
        if not used_ids.isdisjoint(identities) or not exposures.isdisjoint(used_days):
            touches.add(uid)
        event['keys'] = {('fire',i) for i in identities} | {('day',*d) for d in exposures}
        current[uid] = event
        windows.append(dict(uid=uid, context=nearby, **window))
    joined = grouped(current, prior)
    check(not touches and len({w['source'] for w in windows}) == len(windows) > 0,
          'Review possible development overlap or identical window')
    for w in windows:
        w['block'] = joined[w['uid']]
        w['visible_smoke'] = w['first_visible'] = None
    return dict(plan=PLAN, media=refs, original_rejections=recovered, omitted=rejected,
                prior_blocks={uid:joined[uid] for uid in prior}, windows=windows, **OFFLINE)


def main():
    import argparse
    import os
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('plan','fetch','recover','verify'))
    parser.add_argument('root',type=Path)
    parser.add_argument('target',type=Path)
    args = parser.parse_args()
    if args.action == 'plan':
        plan(args.root,args.target)
    elif args.action == 'fetch':
        fetch(args.target)
    elif args.action == 'recover':
        recover(args.target)
    else:
        data = catalogue(args.root,args.target)
        print(freeze(args.target/'inventory.json', data), len(data['windows']),
              len({w['block'] for w in data['windows']}))


if __name__ == '__main__':
    main()

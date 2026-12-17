"""Object-level, offline fire-source verification. No calls to live services.

The reference segmentation uses only independent FIRMS locations and times.
One-to-one credit requires overlap in an exact AHI cell at its assigned scan.
"""
import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path

from generic_agents.fire_thermal import ThermalSample, assess_series
from scripts import fire_cloud_evaluate as cloud
from scripts import fire_cloud_sources as files
from scripts import fire_satellite_match as polar
from scripts import fire_satellite_match_night as diagnosis
from scripts import fire_thermal_replay as replay

CLOUD_HASH = '98f26e9e6878c522e6b3dc50870d36c752d15b876dd087aaea3ef7d98b00d955'


def groups(nodes, *, diagonal=False):
    """Use shared edges and observed 10-minute succession, never a wider hit radius."""
    rest, components = set(nodes), []
    offsets = [(dx, dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1)
               if diagonal or abs(dx)+abs(dy) <= 1]
    for seed in sorted(rest):
        if seed not in rest:
            continue
        rest.remove(seed)
        work, region = [seed], {seed}
        while work:
            minute, x, y = work.pop()
            for dt in (-10, 0, 10):
                for dx, dy in offsets:
                    pt = minute+dt, x+dx, y+dy
                    if pt in rest:
                        work.append(pt)
                        region.add(pt)
                        rest.remove(pt)
        components.append(region)
    return components


def pair(reference, alarms):
    """Maximum cardinality. Prefer larger overlaps, resolve ties deterministically."""
    target = {node: i for i, group in enumerate(alarms) for node in group}
    options = []
    for region in reference:
        overlaps = Counter(target[node] for node in region if node in target)
        options.append(sorted(overlaps, key=lambda j: (-overlaps[j], j)))
    owners = {}

    def assign(i, seen):
        for j in options[i]:
            if j not in seen:
                seen.add(j)
                if j not in owners or assign(owners[j], seen):
                    owners[j] = i
                    return True
        return False

    for i in sorted(range(len(options)), key=lambda k: (len(options[k]), k)):
        assign(i, set())
    return {i: j for j, i in owners.items()}, options


def score(labels, signals, *, diagonal=False, detail=False):
    ref = groups(labels, diagonal=diagonal)
    alerts = groups(signals, diagonal=diagonal)
    chosen, options = pair(ref, alerts)
    related = set().union(*options)
    result = dict(reference=len(ref), alarms=len(alerts), matched=len(chosen),
                  missed=len(ref)-len(chosen), merged=sum(map(bool, options))-len(chosen),
                  split=len(related)-len(chosen), unconfirmed=len(alerts)-len(related))
    if detail:
        result['objects'] = [dict(reference=sorted(region), overlap=options[i],
                                  assigned=chosen.get(i)) for i, region in enumerate(ref)]
        result['groups'] = [sorted(region) for region in alerts]
    return result


def _minute(slot):
    return 60*int(slot[:2])+int(slot[2:])


def _projection(directory):
    return replay._read(directory, files.hsd('20191230', '1300', 7), 7, False).projection


def _history(directory, projection):
    events = []
    for filename in polar.RANGES:
        for row in polar._firms(directory, filename, False):
            if row[14] not in ('0', '2'):
                continue
            if row[8] == 'VIIRS':
                accepted = row[9] in ('n', 'h')
            else:
                accepted = 30 <= float(row[9]) <= 100
            if not accepted:
                continue
            lat, lon = map(float, row[:2])
            if not -45 <= lat <= -30:
                continue
            x, y = polar.grid_cell(projection, lat, lon)
            if 4411 <= y <= 4940:
                events.append((row[5], row[6], row[7], (x, y), row[14]))
    return events


def recurrence(events, day):
    """Compare naive spatial recurrence with conservative static-source tags."""
    days, fixed, vegetation = defaultdict(set), defaultdict(set), set()
    for date, _, _, point, kind in events:
        if date >= day:
            continue
        days[point].add(date)
        if kind == '2':
            fixed[point].add(date)
        else:
            vegetation.add(point)
    return ({p for p, seen in days.items() if len(seen) >= 2},
            {p for p, seen in fixed.items() if len(seen) >= 2} - vegetation)


def _cases(previous, directory):
    for key, day, slots, first, last, area, _ in cloud.CASES:
        archive = previous if key == 'development' else directory
        sequence = diagnosis.SLOTS if key == 'development' else slots
        yield key, day, sequence, [('Terra', first, last, slots[-1])], area, archive
    day, area, matches = polar.CASES[-1]
    slots = sorted({slot for *_, sequence in matches for slot in sequence})
    yield 'daytime', day, slots, [(p, a, b, s[-1]) for p, a, b, s in matches], area, previous


def _read_scans(directory, day, sequence, area):
    def source(slot, band):
        if slot not in ('1310', '1320') or day != '2019-12-30':
            return files.hsd(day.replace('-', ''), slot, band)
        name = f'HS_H08_20191230_{slot}_B{band:02}_FLDK_R20_S0910.DAT.bz2'
        return dict(name=name, sha256=diagnosis.EXTRA[name])

    base, scans, _, missing = replay._cell_inputs(directory, area, source, sequence, False)
    if missing:
        raise FileNotFoundError(missing[0])
    return base, scans


def _series(base, scans, x, y):
    lat, lon, radius = replay._geometry(base, x, y)
    frames = assess_series(ThermalSample(
        satellite='Himawari-8', pixel=(x, y), observed_at=stamps[y][0], observed13_at=stamps[y][1],
        latitude=lat, longitude=lon, uncertainty_m=radius, grid=grid,
        satellite_longitude=base.projection[0]) for stamps, grid in scans.values())
    return dict(zip(scans, frames, strict=True))


def _static_check(events, day, passes, history, tagged, directory, slots):
    """All concurrent type-2 controls in the available segment, never label quiet days."""
    controls = []
    for sat, first, last, anchor in passes:
        points = {(p, time) for date, time, platform, p, kind in events if date == day
                  and first <= time <= last and platform == sat and kind == '2'}
        for (x, y), clock in sorted(points):
            base, scans = _read_scans(directory, day, slots, (x, x, y, y))
            frame = _series(base, scans, x, y)[anchor]
            stamp = datetime.strptime(day+clock, '%Y-%m-%d%H%M').replace(tzinfo=timezone.utc)
            diff = (datetime.fromisoformat(frame['observed_at'])-stamp).total_seconds()
            if abs(diff) <= polar.MAX_SECONDS:
                related = [(s, time) for date, time, s, pt, kind in events if date == day
                           and pt == (x, y) and kind == '0' and any(
                               p == s and a <= time <= b for p, a, b, _ in passes)]
                controls.append(dict(x=x, y=y, stamp=stamp.isoformat(), skew_s=diff,
                                     same_sensor_fire=related.count((sat, clock)),
                                     other_sensor_fire=sum(s != sat for s, _ in related),
                                     repeated=(x, y) in history, known=(x, y) in tagged,
                                     alert=frame['anomaly'] is True, quality=frame['quality'],
                                     b07=frame['bt07_k'], b13=frame['bt13_k']))
    return controls


def _labels(events, day, passes, area, scans):
    result = defaultdict(list)
    for sat, first, last, anchor in passes:
        for date, time, platform, (x, y), kind in events:
            if (date != day or not first <= time <= last or sat != platform or kind != '0'
                    or not (area[0] <= x <= area[1] and area[2] <= y <= area[3])):
                continue
            stamp = datetime.strptime(day+time, '%Y-%m-%d%H%M').replace(tzinfo=timezone.utc)
            if abs((stamp-scans[anchor][0][y][0]).total_seconds()) > polar.MAX_SECONDS:
                raise ValueError('配对超出原始时间窗')
            result[_minute(anchor), x, y].append(stamp)
    if not result:
        raise ValueError('无独立对照')
    return result


def _timing(summary, labels, signals):
    for item in summary['objects']:
        if item['assigned'] is None:
            continue
        hits = set(item['reference']) & set(summary['groups'][item['assigned']])
        node = min(hits, key=lambda k: (signals[k], k))
        item['first_reference'] = min(t for k in item['reference'] for t in labels[k]).isoformat()
        item['first_paired'] = signals[node].isoformat()
        item['scan_offset_s'] = round((signals[node]-min(labels[node])).total_seconds(), 3)


def _profile(summary, area):
    for item in summary['objects']:
        item['edge'] = any(x in area[:2] or y in area[2:] for _, x, y in item['reference'])
        item['area_cells'] = len({(x, y) for _, x, y in item['reference']})
        item['passes'] = len({m for m, _, _ in item['reference']})
    matched = [obj for obj in summary['objects'] if obj['assigned'] is not None]
    summary['single_cell'] = sum(obj['area_cells'] == 1 for obj in summary['objects'])
    summary['single_matched'] = sum(obj['area_cells'] == 1 for obj in matched)
    summary['edge'] = sum(obj['edge'] for obj in summary['objects'])
    summary['edge_matched'] = sum(obj['edge'] for obj in matched)


def _evaluate(case, events, cloud_case):
    key, day, sequence, passes, area, archive = case
    base, scans = _read_scans(archive, day, sequence, area)
    labels = _labels(events, day, passes, area, scans)
    prior, fixed = recurrence(events, day)
    alarms, persistence, revisit, cloud_veto, late = {}, {}, {}, {}, {}
    latencies = []
    anchors = {s for *_, s in passes}
    quality = {(r['x'], r['y']): r for r in cloud_case.get('region', [])}
    for y in range(area[2], area[3]+1):
        for x in range(area[0], area[1]+1):
            data = _series(base, scans, x, y)
            for slot, frame in data.items():
                node = _minute(slot), x, y
                stamp = datetime.fromisoformat(frame['observed_at'])
                active = frame['anomaly'] is True
                if slot not in anchors:
                    if slot > max(anchors) and active:
                        late.setdefault((_minute(max(anchors)), x, y), stamp)
                    continue
                if cloud_case:
                    quality_row = quality[x, y]
                    if quality_row['alert'] != active or quality_row['utc'] != frame['observed_at']:
                        raise ValueError('云矩阵与原始扫描不一致')
                    if quality_row['revisit']:
                        revisit[node] = stamp
                    if quality_row['cloudy']:
                        cloud_veto[node] = stamp
                if not active:
                    continue
                alarms[node] = stamp
                if frame['persistent']:
                    persistence[node] = stamp
                    if node in labels:
                        # Earliest of the three scans that prove persistence,
                        # not the unknown physical ignition time.
                        first = sequence[sequence.index(slot)-2]
                        latencies.append(round((stamp-datetime.fromisoformat(
                            data[first]['observed_at'])).total_seconds(), 3))
    direct = score(labels, alarms, detail=True)
    _timing(direct, labels, alarms)
    persistent = score(labels, persistence, detail=True)
    _timing(persistent, labels, persistence)
    _profile(direct, area)
    _profile(persistent, area)
    result = dict(day=day, area=list(area), slots=list(sequence), anchor_slots=sorted(anchors),
                  source_records=sum(map(len, labels.values())), reference_cells=len(labels),
                  direct=direct, persistent=persistent, diagonal=score(labels, alarms, diagonal=True),
                  confirmation_s=latencies, static=_static_check(events, day, passes, prior, fixed, archive, sequence))
    for label, suppress in (('repeat', prior), ('typed', fixed)):
        kept = {k for k in alarms if k[1:] not in suppress}
        result[label] = dict(removed_reference=sum(k[1:] in suppress for k in labels),
                             removed_hits=len((alarms.keys()-kept) & labels.keys()),
                             retained=score(labels, kept))
    if cloud_case:
        control = cloud_case['ocean']
        if any(r['adjacent'] for r in control):
            raise ValueError('海面无林火对照不成立')
        result['ocean'] = dict(cells=len(control), objects=len(groups({
            (0, r['x'], r['y']) for r in control if r['alert']})))
        result['cloud_veto'] = score(labels, alarms.keys()-cloud_veto.keys())
        result['with_revisit'] = score(labels, alarms.keys() | revisit.keys())
    if max(sequence) > max(anchors):
        # Report delayed support apart from the primary, fixed-window score.
        # Do not credit a subsequent scan in place of the paired observation.
        result['later_only'] = []
        for index, region in enumerate(groups(labels)):
            overlap = region & late.keys()
            if overlap and not any(n in alarms for n in region):
                node = min(overlap, key=lambda n: (late[n], n))
                delay = (late[node]-min(labels[node])).total_seconds()
                result['later_only'].append(dict(group=index, first=late[node].isoformat(),
                                                 offset_s=round(delay, 3)))
    return result


def evaluate(previous, directory):
    layer = (directory / 'comparison.json').read_bytes()
    if sha256(layer).hexdigest() != CLOUD_HASH:
        raise ValueError('云矩阵与冻结版本不符，请先复测云掩膜')
    cloud_data = json.loads(layer)
    events = _history(previous, _projection(previous))
    report = {}
    for case in _cases(previous, directory):
        key = case[0]
        report[key] = _evaluate(case, events, cloud_data[key] if key != 'daytime' else {})
    return report


def main():
    parser = argparse.ArgumentParser(description='按火源片核验同格命中、合并拆分和延迟')
    parser.add_argument('previous', type=Path)
    parser.add_argument('directory', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    report = evaluate(args.previous, args.directory)
    args.output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    polar._store(args.output, json.dumps(report, allow_nan=False, sort_keys=True, separators=(',', ':')).encode())
    for key, result in report.items():
        print(key, {name: result[name]['matched'] for name in ('direct', 'persistent', 'diagonal')},
              'of', result['direct']['reference'])


if __name__ == '__main__':
    main()

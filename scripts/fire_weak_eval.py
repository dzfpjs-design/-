"""Compare an unchanged primary alert path against bounded weak-source checks."""
import argparse
import json
from pathlib import Path

from generic_agents.fire_thermal import ThermalSample, assess_series
from scripts import fire_cloud_evaluate as cloud
from scripts import fire_cluster_eval as objects
from scripts import fire_satellite_match as polar
from scripts import fire_thermal_replay as replay
from scripts import fire_weak_signal as weak

# All strips have complete 10-pixel halos in segment 9/10. No selection of
# individual promising fires or negative locations after scoring.
AREA = (2980, 3230, 4411, 4700)
OCEAN = (3231, 3267, 4583, 4619)
NEW = (
    ('2019-12-29', 'Terra', ('1200', '1210', '1220'), '1227', '1229'),
    ('2020-01-02', 'Aqua', ('1450', '1500', '1510'), '1518', '1520'),
)
TRAIN = tuple((d, 'Terra', slots, first, last) for _, d, slots, first, last, _, _ in cloud.CASES)
HASHES = {
    'HS_H08_20191229_1200_B07_FLDK_R20_S0910.DAT.bz2':
        '8ef64c5f75ff9664ec5585a80b6a2abbffe35e69d611b5ace8ec6caeb8bd6261',
    'HS_H08_20191229_1200_B13_FLDK_R20_S0910.DAT.bz2':
        '188c6cb1efdbd5276c681da495b348d3efb8c03abae3ac3ccc9ba1cb8235c59d',
    'HS_H08_20191229_1210_B07_FLDK_R20_S0910.DAT.bz2':
        '807c50ec29ea5215a06014ccf8ef6d84d3610838ba3b9f93ebeca979fd4ee563',
    'HS_H08_20191229_1210_B13_FLDK_R20_S0910.DAT.bz2':
        'de8ca77fe6dd1ee832fd9077a804771d0a072baf36affd07b3a6cbe0334d2162',
    'HS_H08_20191229_1220_B07_FLDK_R20_S0910.DAT.bz2':
        '52aa11c0de7a8854ce7c1a510b6e27e3502d6f8e2cb58ae8b4f12b3f070c32a5',
    'HS_H08_20191229_1220_B13_FLDK_R20_S0910.DAT.bz2':
        '85a135918d84b397ea349a6e91ee44024d31465f361d9d0219cee9055e277d43',
    'HS_H08_20200102_1450_B07_FLDK_R20_S0910.DAT.bz2':
        'fdc0f81ac4998ee40db469e8ba1042372945a3e9a17ff8ad58100c8b933b3406',
    'HS_H08_20200102_1450_B13_FLDK_R20_S0910.DAT.bz2':
        '667a9980b724d19effb6de16185989a77740c34176421acff3f39fbcaa0130f3',
    'HS_H08_20200102_1500_B07_FLDK_R20_S0910.DAT.bz2':
        '3cb7395a79649fe07b0f35662a056c77778b42f0fe932777757f9f2d6d1a22a2',
    'HS_H08_20200102_1500_B13_FLDK_R20_S0910.DAT.bz2':
        'fe1908b4ebfa1444779dd225c9791eb9a6d7c30f67978ad6a05d0bf7bca41805',
    'HS_H08_20200102_1510_B07_FLDK_R20_S0910.DAT.bz2':
        'ce17a0891bda96a6a69582c8e01fccb4b5afe2b6368b6ac33aedf8d48b778a02',
    'HS_H08_20200102_1510_B13_FLDK_R20_S0910.DAT.bz2':
        '22464c8fafcc4715ee8c30dcc3e983b62a83926161dd4b90459769b2949286a8',
}


def _read(directory, day, slots, download):
    bounds = AREA[0], OCEAN[1], AREA[2], AREA[3]
    if (day, slots) in {(spec[0], spec[2]) for spec in NEW}:
        def source(slot, band):
            name = f"HS_H08_{day.replace('-', '')}_{slot}_B{band:02}_FLDK_R20_S0910.DAT.bz2"
            url = f"{polar.AHI}/{day.replace('-', '/')}/{slot}/{name}"
            return dict(name=name, url=url, sha256=HASHES[name])
        base, scans, _, missing = replay._cell_inputs(directory, bounds, source, slots, download)
        if missing:
            raise FileNotFoundError(missing[0])
        return base, scans
    return objects._read_scans(directory, day, slots, bounds)


def _frame(base, scan, x, y):
    stamps, grid = scan
    lat, lon, radius = replay._geometry(base, x, y)
    sample = ThermalSample(
        satellite='Himawari-8', pixel=(x, y), observed_at=stamps[y][0],
        observed13_at=stamps[y][1], latitude=lat, longitude=lon,
        uncertainty_m=radius, grid=grid, satellite_longitude=base.projection[0])
    return assess_series([sample])[0]


def predict(base, scans, area):
    """Score the entire window without exposing any polar reference records."""
    final = list(scans.values())[-1]
    grids = [grid for _, grid in scans.values()]
    left, right, top, bottom = area
    active, candidates, old = set(), {}, set()
    available = 0
    for y in range(top, bottom+1):
        times = [stamps[y][0] for stamps, _ in scans.values()]
        if any(abs((b-a).total_seconds()-600) > 60 for a, b in zip(times, times[1:])):
            raise ValueError('三次采集间隔与预设不符')
        for x in range(left, right+1):
            pixel = x, y
            pair = grids[-1].get(pixel)
            if not weak._valid(pair):
                continue
            available += 1
            sw, lw = pair
            # Necessary lower bounds of the original night and day triggers.
            # All candidates that can pass still run the unmodified detector.
            frame = None
            if sw >= 310 and sw-lw >= 10:
                frame = _frame(base, final, x, y)
                if frame['anomaly'] is True:
                    active.add(pixel)
                    continue
            if cloud.spectral_support(grids[-1], x, y) and any(
                    cloud.spectral_support(g, x, y) for g in grids[:2]):
                old.add(pixel)
            feat = weak.features(grids, x, y)
            if feat:
                frame = frame or _frame(base, final, x, y)
                if frame['daylight'] != 'night' or frame['quality'] not in ('usable', 'suspect'):
                    continue
                if any(abs((stamps[y][0]-stamps[y][1]).total_seconds()) > 60 for stamps, _ in scans.values()):
                    continue
                candidates[pixel] = dict(**weak.rank(feat), features=feat, original=frame['quality'])
    return active, candidates, old, available


def references(directory, day, platform, first, last, projection, stamps):
    rows = polar._firms(directory, f'modis_{day[:4]}_Australia.csv', False)
    cells, _ = polar.select(rows, day, platform, first, last, projection, AREA)
    if not cells or any(abs((stamps[y][0]-stamp).total_seconds()) > polar.MAX_SECONDS
                        for (_, y), points in cells.items() for stamp, _ in points):
        raise ValueError('独立过境火点为空或未满足时差要求')
    raw, static = set(), set()
    for row in rows:
        if not (row[5] == day and first <= row[6] <= last and row[7] == platform):
            continue
        p = polar.grid_cell(projection, float(row[0]), float(row[1]))
        raw.add(p)
        if row[14] == '2':
            static.add(p)
    return cells, raw, static


def _regions(points):
    return {(0, x, y) for x, y in points}


def metrics(signals, cells, raw, static):
    reference = _regions(cells)
    single = {(x, y) for group in objects.groups(reference) if len(group) == 1 for _, x, y in group}
    controls = {p for p in signals if not any((p[0]+dx, p[1]+dy) in raw
                for dx in range(-2, 3) for dy in range(-2, 3))}
    return dict(cells=len(signals), exact=len(set(signals) & cells.keys()),
                single_total=len(single), single_hits=len(single.intersection(signals)),
                far=len(controls), static=len(static.intersection(signals)),
                groups=objects.score(reference, _regions(signals)))


def case(previous, clouds, fresh, spec, *, download=False):
    day, platform, slots, first, last = spec
    directory = fresh if spec in NEW else (previous if day == '2019-12-30' else clouds)
    base, scans = _read(directory, day, slots, download)
    active, candidates, old, available = predict(base, scans, AREA)
    queues = {method: weak.nominate(candidates, active, night=True, method=method)
              for method in ('spatial', 'repeat', 'score', 'priority')}
    queues['score5'] = queues['score'][:5]
    for method in ('spatial', 'repeat', 'score'):
        queues[method+'_all'] = weak.nominate(candidates, active, night=True, method=method, limit=None)
    water, ocean_scores, _, ocean_count = predict(base, scans, OCEAN)
    coast = cloud.sources.east_coast(clouds, False)
    for x in range(OCEAN[0], OCEAN[1]+1):
        for y in range(OCEAN[2], OCEAN[3]+1):
            lat, lon = base.coordinates(x, y)
            if lon - coast(lat) < .5:
                raise ValueError('海岸对照距离不足')
    cells, raw, static = references(previous, day, platform, first, last, base.projection, scans[slots[-1]][0])
    known = {r for r in raw if OCEAN[0] <= r[0] <= OCEAN[1] and OCEAN[2] <= r[1] <= OCEAN[3]}
    result = dict(platform=platform, slots=list(slots), eligible=available,
                  references=len(cells), primary=metrics(active, cells, raw, static),
                  old=metrics(active | old, cells, raw, static), old_added=metrics(old, cells, raw, static),
                  marine=dict(eligible=ocean_count, primary=len(water), independent=len(known),
                              nominated=len(weak.nominate(ocean_scores, water, night=True))),
                  queues={})
    for method, queue in queues.items():
        after = active.union(queue)
        result['queues'][method] = dict(
            after=metrics(after, cells, raw, static), added=metrics(queue, cells, raw, static),
            outside_old=metrics(set(queue)-old, cells, raw, static),
            picks=[dict(x=x, y=y, exact=(x, y) in cells, was_review=(x, y) in old,
                        reference_count=len(cells.get((x, y), [])), **candidates[x, y]) for x, y in queue])
    return result


def evaluate(previous, clouds, fresh, split, download=False):
    if split not in ('train', 'holdout'):
        raise ValueError('评估阶段不明')
    if {r[0] for r in TRAIN} & {r[0] for r in NEW}:
        raise ValueError('开发与留出时段有交集')
    cases = NEW if split == 'holdout' else TRAIN
    return {spec[0]: case(previous, clouds, fresh, spec, download=download) for spec in cases}


def main():
    parser = argparse.ArgumentParser(description='大范围夜间弱热源补查对照')
    for path in ('previous', 'clouds', 'fresh'):
        parser.add_argument(path, type=Path)
    parser.add_argument('--split', choices=('train', 'holdout'), required=True)
    parser.add_argument('--download', action='store_true')
    args = parser.parse_args()
    args.fresh.mkdir(parents=True, mode=0o700, exist_ok=True)
    report = evaluate(args.previous, args.clouds, args.fresh, args.split, args.download)
    polar._store(args.fresh / f'{args.split}.json',
                 json.dumps(report, allow_nan=False, sort_keys=True, separators=(',', ':')).encode())
    for day, result in report.items():
        print(day, result['primary']['groups'], result['queues']['score']['added']['groups'])


if __name__ == '__main__':
    main()

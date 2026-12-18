"""Offline fixed-source cross checks. Never suppress an alert from a registry match."""
import argparse
from collections import Counter, defaultdict
import csv
from dataclasses import dataclass
from datetime import date
from hashlib import sha256
from math import asin, cos, floor, radians, sin, sqrt
from pathlib import Path
from urllib.request import Request, urlopen
import os

from scripts.fire_cluster_eval import _projection, recurrence
from scripts.fire_neighborhood_data import _extra_firms
from scripts.fire_neighborhood_pins import ARCHIVE
from scripts.fire_satellite_match import FIRMS, grid_cell
from scripts.fire_state_archive import save, store

DIRECTORY = '独立复测'
HISTORY = 'modis_2019_Australia.csv'
CROSS = 'viirs-snpp_2020_Australia.csv'
SLICES = {
    HISTORY: ('MODIS', 0, 25021096, 25021097, 'c24edcdf1bd55862c1e7f897006bcd8d3e00f3d4115a8661f4d687137cabfb39'),
    CROSS: ('SUOMI_VIIRS_C2', 14500000, 26000000, 68015966,
            '8b609bf7ee58b8635c581cbafe937295fd494d47913ef4eb52de426cef8f902b'),
}
FIRST, LAST = '2020-02-05', '2020-05-01'
METHODS = ('two_days', 'prior_type', 'season_cell', 'season_point')
PLAN = dict(
    source='NASA FIRMS Australia', slices=SLICES, modis_2020=ARCHIVE,
    history=['2019-01-01', '2019-12-31'], evaluation=[FIRST, LAST],
    scope='All UTC days, -45 <= latitude <= -30, AHI rows 4411..4940, both day and night.',
    confidence='MODIS 30..100 and Suomi NPP n/h. No selection on current thermal response.',
    two_days='Previous MODIS types 0 or 2 on two different days at same AHI cell.',
    prior_type='Same-cell type 2 on two or more days and no type 0. Historical labels may use retrospective data.',
    season_cell='Without any history type filter, two different days in each of at least 3 calendar quarters at same cell.',
    season_point='Same seasonal test using exact polar position and historical positions <=1 km by great circle.',
    aggregation='Per instrument per UTC day per AHI cell. Any prediction marks unit. Types 0-only, 2-only, mixed separately.',
    primary='MODIS all available eligible records. Also report Suomi NPP separately. Do not pool sensors.',
    gate='More pure type 2 days marked with no additional type 0 or mixed unit vs prior_type, on both sensors.',
    action='Advisory only. No masking of heat anomalies. No extrapolation to AHI detection or absence of fire.',
)

PLAN_SHA = '43049b10b23fa8fc26ce184707f103c1619b5c878b975e74125b2074692ad3c1'


@dataclass(frozen=True)
class Point:
    day: str
    platform: str
    clock: str
    phase: str
    lat: float
    lon: float
    cell: tuple[int, int]


def source(out, name, download):
    folder, first, last, length, pin = SLICES[name]
    path = out/name
    size = last - first + 1
    if not path.exists() and download:
        url = f'{FIRMS}/{folder}/Australia/{name}'
        request = Request(url, headers={'Range': f'bytes={first}-{last}'})
        with urlopen(request, timeout=90) as response:
            expected = f'bytes {first}-{last}/{length}'
            if response.status != 206 or response.headers.get('Content-Range') != expected:
                raise ValueError('FIRMS archive range changed')
            data = response.read(size+1)
        if len(data) != size or sha256(data).hexdigest() != pin:
            raise ValueError('FIRMS file changed')
        store(path, data)
    data = path.read_bytes()
    if len(data) != size or sha256(data).hexdigest() != pin:
        raise ValueError('FIRMS snapshot mismatch')
    lines = data.decode('ascii').splitlines()
    # Whole MODIS year, including final detection. VIIRS is a slice with clipped ends.
    return csv.reader(lines[1:] if name == HISTORY else lines[1:-1])


def points(rows, projection, sensor, *, history=False):
    start, stop = PLAN['history'] if history else PLAN['evaluation']
    first = previous = None
    for row in rows:
        if len(row) != 15 or row[8] != sensor:
            raise ValueError('Sensor or column mismatch')
        lat, lon, _, _, _, day, clock, platform, _, confidence, _, _, _, phase, kind = row
        if previous and day < previous:
            raise ValueError('Out-of-order archive date')
        first, previous = first or day, day
        if not start <= day <= stop:
            continue
        if not (confidence in ('n', 'h') if sensor == 'VIIRS' else 30 <= float(confidence) <= 100):
            continue
        a, b = float(lat), float(lon)
        if not -45 <= a <= -30:
            continue
        x, y = grid_cell(projection, a, b)
        if 4411 <= y <= 4940:
            yield Point(day, platform, clock, phase, a, b, (x, y)), kind
    if not first or not (first == start and previous == stop if history else first < start and previous > stop):
        raise ValueError('Insufficient date coverage')


def bucket(lat, lon):
    # At 30–45 S, 0.02 degrees on each axis is wider than 1 km.
    return floor(lat * 50), floor(lon * 50)


def distance_km(a, b):
    lat, lon = radians(a.lat-b.lat), radians(a.lon-b.lon)
    h = sin(lat/2)**2 + cos(radians(a.lat))*cos(radians(b.lat))*sin(lon/2)**2
    return 12742.0 * asin(min(1, sqrt(h)))


def seasonal(days):
    quarters = Counter((date.fromisoformat(day).month - 1)//3 for day in set(days))
    return sum(count >= 2 for count in quarters.values()) >= 3


class Registry:
    def __init__(self, history):
        prior, daily, self.spatial = [], defaultdict(set), defaultdict(list)
        for point, kind in history:
            if not PLAN['history'][0] <= point.day <= PLAN['history'][1]:
                raise ValueError('Future observation in registry')
            daily[point.cell].add(point.day)
            self.spatial[bucket(point.lat, point.lon)].append(point)
            if kind in ('0', '2'):
                prior.append((point.day, point.clock, point.platform, point.cell, kind))
        self.repeated, self.typed = recurrence(prior, FIRST)
        self.long = {c for c, days in daily.items() if seasonal(days)}

    def predict(self, point):
        if not FIRST <= point.day <= LAST:
            raise ValueError('Outside holdout period')
        i, j = bucket(point.lat, point.lon)
        dates = {p.day for x in range(i-1, i+2) for y in range(j-1, j+2)
                 for p in self.spatial.get((x, y), ()) if distance_km(point, p) <= 1}
        cell = point.cell
        return dict(two_days=cell in self.repeated, prior_type=cell in self.typed,
                    season_cell=cell in self.long, season_point=seasonal(dates))


def compare(samples):
    """All detections for one UTC date, instrument and AHI cell form a single unit."""
    units = defaultdict(list)
    for point, flags, kind in samples:
        if kind in ('0', '2'):
            units[point.day, point.cell].append((point, flags, kind))
    result = []
    for (day, cell), group in sorted(units.items()):
        kinds = {kind for _, _, kind in group}
        label = 'mixed' if len(kinds) > 1 else 'fixed' if '2' in kinds else 'vegetation'
        marks = {m: any(flags[m] for _, flags, _ in group) for m in METHODS}
        result.append(dict(day=day, cell=list(cell), label=label, marks=marks, count=len(group),
                           platforms=sorted({p.platform for p, _, _ in group}),
                           phases=sorted({p.phase for p, _, _ in group})))
    return result


def score(units):
    counts = {}
    for label in ('fixed', 'vegetation', 'mixed'):
        subset = [x for x in units if x['label'] == label]
        counts[label] = dict(total=len(subset), cells=len({tuple(x['cell']) for x in subset}))
        for method in METHODS:
            positive = [x for x in subset if x['marks'][method]]
            counts[label][method] = dict(
                marked=len(positive), cells=len({tuple(x['cell']) for x in positive}),
                gained=sum(not x['marks']['prior_type'] for x in positive),
                lost=sum(x['marks']['prior_type'] and not x['marks'][method] for x in subset))
    return counts


def improves(counts, method):
    # No new vegetation or mixed units, even if the method stops marking other units.
    return (counts['fixed'][method]['marked'] > counts['fixed']['prior_type']['marked']
            and all(counts[label][method]['gained'] == 0 for label in ('vegetation', 'mixed')))


def evaluate(directory, download=False):
    out = directory/DIRECTORY
    out.mkdir(mode=0o700, exist_ok=True)
    if save(out/'plan.json', PLAN) != PLAN_SHA:
        raise ValueError('Selection plan changed')
    projection = _projection(directory/'交叉核验')
    registry = Registry(points(source(out, HISTORY, download), projection, 'MODIS', history=True))
    report = dict(plan=PLAN_SHA, code=sha256(Path(__file__).read_bytes()).hexdigest(),
                  registry=dict(two_days=len(registry.repeated), prior_type=len(registry.typed),
                                season_cell=len(registry.long)), checks={})
    for sensor in ('MODIS', 'VIIRS'):
        rows = (_extra_firms(directory/'邻域评估', False) if sensor == 'MODIS' else source(out, CROSS, download))
        cases = list(points(rows, projection, sensor))
        predictions = [dict(point=vars(p), marks=registry.predict(p)) for p, _ in cases]
        before = save(out/f'{sensor}-predictions.json', predictions)
        units = compare((p, record['marks'], kind)
                        for (p, kind), record in zip(cases, predictions, strict=True))
        after = save(out/f'{sensor}-day-cells.json', units)
        report['checks'][sensor] = dict(records=dict(Counter(k for _, k in cases)), predictions=before,
                                         observations=after, counts=score(units))
    report['passed'] = {m: all(improves(s['counts'], m) for s in report['checks'].values())
                        for m in ('season_cell', 'season_point')}
    return save(out/'report.json', report)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('satellite', type=Path)
    parser.add_argument('--download', action='store_true', help='Fetch two additional NASA archives')
    options = parser.parse_args()
    os.umask(0o077)
    print(evaluate(options.satellite, options.download))

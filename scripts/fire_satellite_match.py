"""Independent FIRMS overpasses vs a frozen AHI detector, no live observations.

PYTHONPATH=src:. python -m scripts.fire_satellite_match PRIVATE_DIRECTORY [--download]
"""
import argparse
import csv
from collections import Counter, defaultdict
from datetime import datetime, timezone
from hashlib import sha256
import json
from math import atan2, cos, degrees, floor, hypot, radians, sin, sqrt
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import Request, urlopen

from generic_agents.fire_thermal import ThermalSample, assess_series
from scripts import fire_thermal_replay as replay
from scripts import himawari_fire_sample as archive

FIRMS = 'https://firms.modaps.eosdis.nasa.gov/data/country'
AHI = 'https://noaa-himawari8.s3.amazonaws.com/AHI-L1b-FLDK'
MAX_SECONDS = 360
# Inclusive byte ranges in NASA's country archives. Both ends of the chosen
# overpass must lie strictly inside the retained CSV interval.
RANGES = {
    'modis_2019_Australia.csv': ('23821097-25021096', 25021097),
    'modis_2020_Australia.csv': ('0-1800000', 12487063),
    'viirs-snpp_2019_Australia.csv': ('122081711-126681710', 126681711),
    'viirs-snpp_2020_Australia.csv': ('0-6600000', 68015966),
}
# Date, fixed evaluation window from the earlier exercise, and overpasses
# in UTC. Each target has two preceding scans for the persistence test.
# The HSD 14:40 slot for 2019-12-30 is absent. Retain its unmatched counts.
CASES = (
    ('2019-12-30', archive.BOX, (
        ('Terra', '1310', '1311', ('1240', '1250', '1300')),
        ('Aqua', '1449', '1449', ()),
        ('N', '1514', '1515', ('1450', '1500', '1510')),
    )),
    ('2020-01-04', replay.DAY_BOX, (
        ('N', '0400', '0401', ('0330', '0340', '0350')),
        ('Aqua', '0404', '0405', ('0340', '0350', '0400')),
    )),
)
# Pin every input, including exact, possibly partial, FIRMS downloads.
DIGESTS = {
    'HS_H08_20191230_1240_B07_FLDK_R20_S0910.DAT.bz2':
        'c23c794f8497c57a4a0a15939a9d3418fe10e9df30663497aa0c07fa79f129e4',
    'HS_H08_20191230_1240_B13_FLDK_R20_S0910.DAT.bz2':
        '83073578c7de76a27a9e729c4843abb6b6eb1c9497deb56a92f854c7c5a3e434',
    'HS_H08_20191230_1250_B07_FLDK_R20_S0910.DAT.bz2':
        '5f7a8997e46587559987af4c32bfb74bf597ba9cc9d49fbded76361633a74ce3',
    'HS_H08_20191230_1250_B13_FLDK_R20_S0910.DAT.bz2':
        '1f237d0465bb265ff98b113c7ede536e7c7c178d11b2d9af262460318df18120',
    'HS_H08_20191230_1300_B07_FLDK_R20_S0910.DAT.bz2':
        '576454d6de7bb904261aecef3723311e40cec600815545888d0775b872e755d2',
    'HS_H08_20191230_1300_B13_FLDK_R20_S0910.DAT.bz2':
        '90114ecfa96a2fde38d6144f5e3dbf337b1ebd957e35c298e89e271104417c68',
    'HS_H08_20191230_1450_B07_FLDK_R20_S0910.DAT.bz2':
        '0522587667b881d75e55d1142fcb09b7fb330c35ac2a319e910eb0bc67aea435',
    'HS_H08_20191230_1450_B13_FLDK_R20_S0910.DAT.bz2':
        'f576031a588d25fda9fb439d7f6f00c36d814c09efd3a1fefeb443f7bfc12dd5',
    'HS_H08_20191230_1500_B07_FLDK_R20_S0910.DAT.bz2':
        'b6b7da4c66bed55b5ccb3e847fc3734538c2fdea1f3f88e145cecf3820fd9a8e',
    'HS_H08_20191230_1500_B13_FLDK_R20_S0910.DAT.bz2':
        '31a7007f512accde9dbcfaf704729fad081ac62b23bba3593b143369704ed61b',
    'HS_H08_20191230_1510_B07_FLDK_R20_S0910.DAT.bz2':
        '64db1b675cdfdeedb1f7f42d45e597c592c1da0398a04970f2ddc064155489c1',
    'HS_H08_20191230_1510_B13_FLDK_R20_S0910.DAT.bz2':
        'f5e0df0a0d8a1ad1d3f9c67bc781fcee7f43862c3484d9ff3e09905118b3fed1',
    'HS_H08_20200104_0330_B07_FLDK_R20_S0910.DAT.bz2':
        'df1758bb75451dafd25026dcf2062f959a22d85400950b72436695aa9ba08c55',
    'HS_H08_20200104_0330_B13_FLDK_R20_S0910.DAT.bz2':
        'fd603846978611eb2215fee49c8324b0a5f832ee3f9a80769a55a754fabcf9e7',
    'HS_H08_20200104_0340_B07_FLDK_R20_S0910.DAT.bz2':
        '8a4c40a1962ee6e73ce5119e0a6e1ccfe77e65147054a14e9c0e2b3a905ac413',
    'HS_H08_20200104_0340_B13_FLDK_R20_S0910.DAT.bz2':
        '1e4d6d9af4ae4214f97d4ff414a629342758a62103ac4a32e2885d72565868a0',
    'HS_H08_20200104_0350_B07_FLDK_R20_S0910.DAT.bz2':
        'a7a48b07a33fb82a917d2fb9389411bb38527f04cc23c80f6f797cbfefa923b2',
    'HS_H08_20200104_0350_B13_FLDK_R20_S0910.DAT.bz2':
        '95daf024217b1b3a32bed73ed56229ff48fe95d21278deca148b3f13e9f767b2',
    'HS_H08_20200104_0400_B07_FLDK_R20_S0910.DAT.bz2':
        'a4350a99dba47a8a472e26c37de3936b12cc3e3682d1c3e037b999c05b81d3e5',
    'HS_H08_20200104_0400_B13_FLDK_R20_S0910.DAT.bz2':
        '4172ec325df69ecd8c01f4bc16bea441591ca0aa54f54eda8dc0477e9aeb9fed',
    'modis_2019_Australia.csv':
        'ee951d3c2e031c79ba66056ea2d08ecf532791ec0896bdd9e92849525d7a869b',
    'modis_2020_Australia.csv':
        'cc28e3e07a002b59521e9a2271cb22f4176da485d27d77fe4881440c90629a27',
    'viirs-snpp_2019_Australia.csv':
        'fef61eed6a0f33aa8580ef0503164c2a1554b83c741300a38af827b7ea07c2f4',
    'viirs-snpp_2020_Australia.csv':
        'b9d0d236da063742c47e80e6df9afa2b3787cf99e6bf0e28fef629bf217402b7',
}


def grid_cell(projection, latitude, longitude):
    """Locate a FIRMS centre in an HSD pixel, never search for a nearby detection."""
    lon0, cf, lf, cx, cy, height, a, b = projection
    lat, dl = radians(latitude), radians(longitude-lon0)
    k = (b/a)**2
    n = a / sqrt(cos(lat)**2 + k*sin(lat)**2)
    x, y, z = n*cos(lat)*cos(dl), n*cos(lat)*sin(dl), n*k*sin(lat)
    if height*x <= a*a:
        raise ValueError('火点不在卫星可见区域内')
    col = cx + cf*degrees(atan2(y, height-x)) / 65536
    line = cy + lf*degrees(atan2(-z, hypot(height-x, y))) / 65536
    return floor(col+.5), floor(line+.5)


def _store(path, content):
    with NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        handle.write(content)
    Path(handle.name).replace(path)


def _firms(directory, filename, download):
    span, length = RANGES[filename]
    size = 1 + int(span.split('-')[1]) - int(span.split('-')[0])
    path = directory / filename
    if not path.exists() and download:
        folder = 'MODIS' if filename.startswith('modis') else 'SUOMI_VIIRS_C2'
        request = Request(f'{FIRMS}/{folder}/Australia/{filename}', headers={'Range': f'bytes={span}'})
        with urlopen(request, timeout=120) as response:
            if response.status != 206 or response.headers.get('Content-Range') != f'bytes {span}/{length}':
                raise ValueError('NASA 文件范围或版本已变，请重新核对归档')
            payload = response.read(size+1)
        if sha256(payload).hexdigest() != DIGESTS[filename]:
            raise ValueError(f'下载校验未通过 {filename}')
        _store(path, payload)
    with path.open('rb') as handle:
        payload = handle.read(size+1)
    if sha256(payload).hexdigest() != DIGESTS[filename]:
        raise ValueError(f'文件校验未通过 {filename}')
    # Skip partial lines at both ends. At byte zero the first line is a header.
    lines = payload.decode('ascii').splitlines()[1:-1]
    return list(csv.reader(lines))


def select(rows, day, platform, first, last, projection, box):
    """Use presumed vegetation fires with nominal or high confidence."""
    if not (rows and (rows[0][5], rows[0][6]) < (day, first)
            and (rows[-1][5], rows[-1][6]) > (day, last)):
        raise ValueError('火点档案未完整覆盖过境时间')
    left, right, top, bottom = box
    counts = Counter()
    cells = defaultdict(list)
    for record in rows:
        if len(record) != 15:
            raise ValueError('火点档案字段不完整')
        lat, lon, _, _, _, date, clock, sat, sensor, confidence, _, _, frp, _, kind = record
        if day != date or sat != platform or not first <= clock <= last:
            continue
        x, y = grid_cell(projection, float(lat), float(lon))
        if not (left <= x <= right and top <= y <= bottom):
            continue
        counts['in_area'] += 1
        if kind != '0':
            counts['other_type'] += 1
            continue
        if sensor != ('VIIRS' if platform == 'N' else 'MODIS'):
            raise ValueError('火点档案平台与传感器不一致')
        accepted = confidence in ('n', 'h') if sensor == 'VIIRS' else 30 <= float(confidence) <= 100
        if not accepted:
            counts['low_confidence'] += 1
            continue
        stamp = datetime.strptime(day+clock, '%Y-%m-%d%H%M').replace(tzinfo=timezone.utc)
        cells[x, y].append((stamp, float(frp)))
        counts['accepted'] += 1
    return cells, {k: counts[k] for k in ('in_area', 'other_type', 'low_confidence', 'accepted')}


def match(cells, scans, projection):
    """One assessment per occupied cell per acquisition. Never use future frames."""
    results = []
    for (x, y), points in sorted(cells.items()):
        row = dict(x=x, y=y, reference_count=len(points),
                   mw=round(sum(frp for _, frp in points), 3),
                   reference_utc=sorted({stamp.isoformat() for stamp, _ in points}))
        if not scans:
            results.append(dict(row, quality='no_scan'))
            continue
        target = scans[-1][0][y][0]
        skew = max(abs((target-stamp).total_seconds()) for stamp, _ in points)
        row.update(ahi_utc=target.isoformat(), skew_s=round(skew, 3))
        if skew > MAX_SECONDS:
            results.append(dict(row, quality='time_gap'))
            continue
        latitude, longitude, radius = replay._geometry(projection, x, y)
        result = assess_series(ThermalSample(
            satellite='Himawari-8', pixel=(x, y), observed_at=stamps[y][0],
            observed13_at=stamps[y][1], latitude=latitude, longitude=longitude,
            uncertainty_m=radius, grid=grid, satellite_longitude=projection.projection[0])
            for stamps, grid in scans)[-1]
        fields = ('quality', 'anomaly', 'absolute_candidate', 'persistent', 'consecutive',
                  'daylight', 'bt07_k', 'bt13_k', 'latitude', 'longitude', 'reason')
        results.append(dict(row, **{key: result[key] for key in fields}))
    return results


def summarize(rows):
    paired = [r for r in rows if r['quality'] not in ('time_gap', 'no_scan')]
    return dict(cells=len(rows), paired=len(paired), available=sum(r['quality'] == 'usable' for r in paired),
                hits=sum(r['anomaly'] is True for r in paired),
                persistent=sum(r['persistent'] for r in paired),
                absolute=sum(r['absolute_candidate'] for r in paired),
                quality=dict(Counter(r['quality'] for r in rows)),
                max_seconds=max((r['skew_s'] for r in paired), default=None))


def evaluate(directory, download=False):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    data = {}
    for day, box, passes in CASES:
        def source(slot, band):
            name = f"HS_H08_{day.replace('-', '')}_{slot}_B{band:02}_FLDK_R20_S0910.DAT.bz2"
            return dict(name=name, url=f"{AHI}/{day.replace('-', '/')}/{slot}/{name}",
                        sha256=DIGESTS[name])
        slots = sorted({slot for *_, sequence in passes for slot in sequence})
        base, scans, _, missing = replay._cell_inputs(directory, box, source, slots, download)
        if missing:
            raise FileNotFoundError(f'缺少已登记的葵花文件 {missing[0]}')
        for platform, first, last, sequence in passes:
            prefix = 'viirs-snpp' if platform == 'N' else 'modis'
            name = f'{prefix}_{day[:4]}_Australia.csv'
            cells, filtering = select(_firms(directory, name, download), day, platform,
                                      first, last, base.projection, box)
            rows = match(cells, [scans[slot] for slot in sequence], base)
            label = {'N': 'SNPP-VIIRS', 'Terra': 'Terra-MODIS', 'Aqua': 'Aqua-MODIS'}[platform]
            data[f'{day} {first}-{last} {label}'] = dict(
                source=name, window=list(box), hsd_slots=list(sequence), filtering=filtering,
                summary=summarize(rows), cells=rows)
    if not any(record['summary']['paired'] for record in data.values()):
        raise ValueError('本次没有可对照的独立火点')
    return data


def main():
    parser = argparse.ArgumentParser(description='对照 NASA FIRMS 极轨火点，核查同地点葵花热异常')
    parser.add_argument('directory', type=Path)
    parser.add_argument('--download', action='store_true')
    options = parser.parse_args()
    report = evaluate(options.directory, options.download)
    text = json.dumps(report, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(',', ':'))
    _store(options.directory / 'matched.json', text.encode())
    for name, item in report.items():
        print(name, item['filtering'], item['summary'])


if __name__ == '__main__':
    main()

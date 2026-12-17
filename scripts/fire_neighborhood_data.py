"""Input handling for the strictly offline neighborhood study."""
import csv
from datetime import datetime, timedelta
from hashlib import sha256
from urllib.request import Request, urlopen

from scripts import fire_weak_eval as prior
from scripts import fire_weak_temporal as previous
from scripts.fire_satellite_match import AHI, FIRMS, MAX_SECONDS, grid_cell, select, _store

DEV = prior.TRAIN + prior.NEW + previous.UNSEEN
AREA = prior.AREA
WATER = prior.OCEAN
# The same 10-pixel halo as the primary replay. No labels enter the stack.
X0, Y0 = AREA[0]-10, AREA[2]-10
SHAPE = (AREA[3]-Y0+11, WATER[1]-X0+11)


def _spec(text):
    day, sat, anchor, start, end = text.split()
    stamp = datetime.strptime(day+anchor, '%Y-%m-%d%H%M')
    slots = tuple((stamp-timedelta(minutes=m)).strftime('%H%M') for m in (20, 10, 0))
    return day, sat, slots, start, end


HOLDOUT = tuple(map(_spec, """2020-01-08 Terra 1300 1304 1305
2020-01-09 Aqua 1520 1525 1526
2020-01-12 Terra 1230 1240 1240
2020-01-13 Terra 1310 1323 1323
2020-01-14 Aqua 1540 1544 1544
2020-01-29 Terra 1310 1323 1323
2020-01-30 Aqua 1540 1544 1544
2020-02-01 Aqua 1520 1531 1532
2020-02-03 Aqua 1510 1519 1520
2020-02-04 Terra 1240 1246 1247""".splitlines()))


def read(directory, previous_hsd, clouds, weak, spec, download=False):
    if spec in previous.UNSEEN:
        return previous._read(weak / '分层核验' / '留出', spec)
    day, _, slots, _, _ = spec
    if spec in DEV:
        origin = weak if spec in prior.NEW else (previous_hsd if day == '2019-12-30' else clouds)
        return prior._read(origin, day, slots, False)
    if spec not in HOLDOUT or day in {r[0] for r in DEV}:
        raise ValueError('留出时间与开发时间重合或未登记')
    from scripts.fire_neighborhood_pins import PINS

    def source(slot, band):
        name = f"HS_H08_{day.replace('-', '')}_{slot}_B{band:02}_FLDK_R20_S0910.DAT.bz2"
        url = f"{AHI}/{day.replace('-', '/')}/{slot}/{name}"
        return dict(name=name, url=url, sha256=PINS[name])
    bounds = AREA[0], WATER[1], AREA[2], AREA[3]
    base, scans, _, missing = prior.replay._cell_inputs(directory/'sealed', bounds, source, slots, download)
    if missing:
        raise FileNotFoundError(missing[0])
    return base, scans


def compose(scans):
    import numpy as np
    if len(scans) != 3:
        raise ValueError('缺少三时次双波段数据')
    stack = np.full((3, 2, *SHAPE), np.nan, dtype=np.float32)
    for index, (_, grid) in enumerate(scans.values()):
        for (x, y), (a, b) in grid.items():
            if prior.weak._valid((a, b)):
                stack[index, 0, y-Y0, x-X0] = a
                stack[index, 1, y-Y0, x-X0] = b
    return stack


def night(base, scans):
    sequence = list(scans.values())
    for y in range(AREA[2], AREA[3]+1):
        stamps = [s[y] for s, _ in sequence]
        if (any(b is None or abs((a-b).total_seconds()) > 60 for a, b in stamps)
                or any(abs((b[0]-a[0]).total_seconds()-600) > 60 for a, b in zip(stamps, stamps[1:]))):
            raise ValueError('扫描时间不适合时序核查')
    return all(prior._frame(base, sequence[-1], x, y)['daylight'] == 'night'
               for x in (AREA[0], WATER[1]) for y in (AREA[2], AREA[3]))


def baseline(base, scans, area):
    active, ranked, _, count = prior.predict(base, scans, area)
    original = prior.weak.nominate(ranked, active, night=True)
    return active, original, count


def _extra_firms(directory, download):
    from scripts.fire_neighborhood_pins import ARCHIVE
    name = 'modis_2020_Australia.csv'
    path = directory / name
    if not path.exists() and download:
        req = Request(f'{FIRMS}/MODIS/Australia/{name}', headers={'Range': 'bytes=1750000-4550000'})
        with urlopen(req, timeout=65) as response:
            if response.status != 206 or response.headers.get('Content-Range') != 'bytes 1750000-4550000/12487063':
                raise ValueError('FIRMS 档案范围变化')
            raw = response.read(2_800_002)
        if sha256(raw).hexdigest() != ARCHIVE:
            raise ValueError('FIRMS 档案内容变化')
        _store(path, raw)
    with path.open('rb') as f:
        raw = f.read(2_800_002)
    if sha256(raw).hexdigest() != ARCHIVE:
        raise ValueError('FIRMS 校验失败')
    return list(csv.reader(raw.decode('ascii').splitlines()[1:-1]))


def controls(directory, previous_hsd, spec, base, scans, download=False):
    day, platform, slots, first, last = spec
    if spec in DEV:
        return prior.references(previous_hsd, day, platform, first, last, base.projection, scans[slots[-1]][0])
    rows = _extra_firms(directory, download)
    cells, _ = select(rows, day, platform, first, last, base.projection, AREA)
    stamps = scans[slots[-1]][0]
    if not cells or any(abs((stamps[y][0]-stamp).total_seconds()) > MAX_SECONDS
                        for (_, y), points in cells.items() for stamp, _ in points):
        raise ValueError('独立火点未满足原匹配时间窗')
    raw, fixed = set(), set()
    for row in rows:
        if row[5] == day and row[7] == platform and first <= row[6] <= last:
            xy = grid_cell(base.projection, float(row[0]), float(row[1]))
            raw.add(xy)
            if row[14] == '2':
                fixed.add(xy)
    return cells, raw, fixed


def cloud_at(directory, clouds, spec, download=False):
    """Independent daily cloud fraction for post-scoring only. No interpolation."""
    from PIL import Image
    from xml.etree.ElementTree import parse
    from scripts.fire_cloud_sources import _local
    from scripts.fire_neighborhood_pins import TILES

    day, sat = spec[:2]
    palette = {tuple(map(int, item.get('rgb').split(','))): int(item.get('sourceValue'))
               for item in parse(_local(clouds, 'cloud_f.xml', False)).iter('ColorMapEntry')
               if item.get('transparent') == 'false'}
    tiles = {}
    for row in (13, 14):
        name = f'{day}-{sat}-{row}.png'
        path = directory / 'tiles' / name
        if download and not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            url = (f'https://gibs.earthdata.nasa.gov/wmts/epsg4326/best/MODIS_{sat}_Cloud_Fraction_Night'
                   f'/default/{day}/2km/5/{row}/36.png')
            with urlopen(url, timeout=30) as stream:
                raw = stream.read(1_000_000)
            if sha256(raw).hexdigest() != TILES[name]:
                raise ValueError('云量版本已变')
            _store(path, raw)
        with path.open('rb') as f:
            if sha256(f.read(1_000_000)).hexdigest() != TILES[name]:
                raise ValueError('云量校验失败')
            f.seek(0)
            with Image.open(f) as image:
                if image.size != (512, 512):
                    raise ValueError('云量格网错误')
                tiles[row] = image.convert('RGBA')

    def sample(lat, lon):
        row, v = divmod(int((90-lat)*512/9), 512)
        col, u = divmod(int((180+lon)*512/9), 512)
        if col != 36 or row not in tiles:
            return None
        rgba = tiles[row].getpixel((u, v))
        return palette.get(rgba[:3]) if rgba[3] == 255 else None

    return sample

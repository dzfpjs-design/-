"""Sanity check the NASA daily raster registration against FIRMS temperatures."""
import argparse
from collections import Counter
from hashlib import sha256
from pathlib import Path
from statistics import median
from urllib.request import urlopen
from xml.etree.ElementTree import parse

from scripts.fire_cloud_evaluate import CASES
from scripts.fire_cloud_sources import hsd
from scripts.fire_satellite_match import _firms, _store, grid_cell, replay

PRODUCT = 'https://gibs.earthdata.nasa.gov'
FILES = {
    'B31-2019-12-30-28-73.png': '15e96817065e461a6017bb0543ba4c03817b4083fc25424f269b4a0ded67c745',
    'B31-2020-01-01-27-72.png': '4ddec5371cc553b788943114d358d904974cb3563f2b58b599dc121677b1a0d8',
    'B31-2020-01-01-27-73.png': 'a2777ef4a50a87f20c81a814061d4bf7a92f5ff57a001eb3617acdf61847c61c',
    'B31-2020-01-03-28-72.png': '5dd5e80dca84a284723e47254d3bfdbd947699649656f1f3aa449cb7d8322e05',
    'b31.xml': 'df1f877e98bae0d9ca927cea850137e0ca07d17d9c3ea68e35689afff4a2c298',
}


def _asset(directory, name, online):
    path = directory / name
    url = PRODUCT + '/colormaps/v1.3/MODIS_Brightness_Temp_Band31.xml'
    if name != 'b31.xml':
        url = (PRODUCT + '/wmts/epsg4326/best/MODIS_Terra_Brightness_Temp_Band31_Night/default/'
               + name[4:14] + '/1km/6/' + name[15:17] + '/' + name[18:])
    if online and not path.exists():
        with urlopen(url, timeout=30) as response:
            payload = response.read(1_000_000)
        if sha256(payload).hexdigest() != FILES[name]:
            raise ValueError('NASA 亮温图层下载校验失败')
        _store(path, payload)
    with path.open('rb') as source:
        if sha256(source.read(1_000_000)).hexdigest() != FILES[name]:
            raise ValueError('NASA 亮温图层校验失败')
    return path


def check(directory, previous, *, download=False):
    from PIL import Image
    palette = {}
    for item in parse(_asset(directory, 'b31.xml', download)).iter('ColorMapEntry'):
        if item.get('transparent') == 'false':
            bounds = item.get('value')[1:-1].split(',')
            if len(bounds) == 2 and 'INF' not in item.get('value'):
                palette[tuple(map(int, item.get('rgb').split(',')))] = sum(map(float, bounds))/2
    tiles = {}
    for name in FILES:
        if name.endswith('.png'):
            with Image.open(_asset(directory, name, download)) as image:
                tiles[name] = image.convert('RGBA')
    results = {}
    for key, day, slots, first, last, area, _ in CASES:
        source = hsd(day.replace('-', ''), slots[-1], 7)
        base = replay._read(previous if key == 'development' else directory, source, 7, False)
        grid, errors = Counter(), []
        for row in _firms(previous, f'modis_{day[:4]}_Australia.csv', False):
            if (row[5] != day or row[7] != 'Terra' or not first <= row[6] <= last
                    or row[14] != '0' or float(row[9]) < 30):
                continue
            lat, lon = map(float, row[:2])
            x, y = grid_cell(base.projection, lat, lon)
            if not (area[0] <= x <= area[1] and area[2] <= y <= area[3]):
                continue
            grid[x, y] += 1
            r, v = divmod(int((90-lat)*512/4.5), 512)
            c, u = divmod(int((180+lon)*512/4.5), 512)
            color = tiles[f'B31-{day}-{r}-{c}.png'].getpixel((u, v))
            if color[3] == 255 and color[:3] in palette:
                errors.append(abs(palette[color[:3]]-float(row[11])))
        results[key] = dict(cells=len(grid), points=sum(grid.values()), compared=len(errors),
                            median_abs_k=round(median(errors), 3) if errors else None)
    return results


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='比对 NASA 夜间亮温图和 FIRMS 档案')
    parser.add_argument('directory', type=Path)
    parser.add_argument('previous', type=Path)
    parser.add_argument('--download', action='store_true')
    args = parser.parse_args()
    print(check(args.directory, args.previous, download=args.download))

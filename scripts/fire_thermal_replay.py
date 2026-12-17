"""Reproducible offline day/night replay. No workspace writes or equipment access.

Run with PYTHONPATH=src:. python -m scripts.fire_thermal_replay --archive PATH
--day PATH. Pass --download to fetch missing digest-pinned public samples.
"""
import argparse
import bz2
from collections import Counter
from datetime import datetime
import hashlib
import json
from math import ceil
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import urlopen

from generic_agents.fire_thermal import ThermalSample, assess_series, attributes, distance_m
from scripts import himawari_fire_sample as archive

# 4 January 2020. Slot 0240 was absent from the archive. The region was
# fixed before consulting retrieved values, west of Cooma in southern NSW.
DAY_BOX = (3051, 3101, 4532, 4582)
DAY_SLOTS = ('0150', '0200', '0210', '0220', '0230')
DAY_REFERENCE = 'https://cimss.ssec.wisc.edu/satellite-blog/archives/35342'
DAY_ARCHIVE = 'https://noaa-himawari8.s3.amazonaws.com/AHI-L1b-FLDK/2020/01/04'
DAY_DIGESTS = {
    ('0150', 13): '8b9885a2e88bcbf7e275f98f5860f0a6988dba854d7c9ac5dc65625a2664c75b',
    ('0150', 7): '3e555219405b3daa98546db56a11ed282c4b63aa673eb1a6cdfa989fbccfab0e',
    ('0200', 13): '22e0d4e4033ab420f02be0f172c5452dd5db2fa0428960aa2dac98cca1fb4cf8',
    ('0200', 7): '207a1ecc331a62e263644e227ed11aeed94e36ee8b9e5bee8e393ae7f75cb4e6',
    ('0210', 13): '2742df7a63cd0395d14516ead922654bf96f4a72f837be8c92f99208ab31b9e8',
    ('0210', 7): '2c76420039c9a66a20497c8c8c312fc774d7bb6febecb0688129f8ba0b724223',
    ('0220', 13): '8c8887c393abaa5621a75f8147737d5bc6b4ffca0b4dfdbcab3e447a1335466d',
    ('0220', 7): '744c44bd016e0d6abae003b5862fd23a4bbca39181711363099b9bfc5670233a',
    ('0230', 13): '725f1446804c871f3669e17268d87b9bffd7c7444962fb28f91b31cdc48b466d',
    ('0230', 7): '2e452c5600eb015ae2fb0868e91b1d840ed20244b6b6bd5c6fd5977ffd9fe4c6',
}


def _day_source(slot, band):
    name = f'HS_H08_20200104_{slot}_B{band:02}_FLDK_R20_S0910.DAT.bz2'
    return dict(name=name, url=f'{DAY_ARCHIVE}/{slot}/{name}', sha256=DAY_DIGESTS[slot, band])


def _read(directory, info, band, download):
    path = directory / info['name']
    if path.exists():
        with path.open('rb') as file:
            value = file.read(4_000_000)
    elif download:
        with urlopen(info['url'], timeout=45) as stream:
            value = stream.read(4_000_000)
    else:
        return None
    if hashlib.sha256(value).hexdigest() != info['sha256']:
        raise ValueError(f'Unexpected HSD content for {path.name}')
    segment = archive.Segment(bz2.decompress(value), band)
    if not path.exists():
        directory.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=directory, delete=False) as tmp:
            tmp.write(value)
        Path(tmp.name).replace(path)
    return segment


def _grid(pair, box):
    a, b = pair
    if a is None or b is None:
        return {}
    left, right, top, bottom = box
    # Include the entire halo; the edges of the selected evaluation square
    # must not lose valid background observations from the source file.
    grid = {}
    for y in range(top-10, bottom+11):
        for x in range(left-10, right+11):
            sw, lw = a.value(x, y), b.value(x, y)
            if sw and lw:
                grid[x, y] = sw[2], lw[2]
    return grid


def _geometry(projection, x, y):
    lat, lon = projection.coordinates(x, y)
    radius = max(distance_m(lat, lon, *projection.coordinates(x+dx, y+dy))
                 for dx in (-.5, .5) for dy in (-.5, .5))
    return lat, lon, ceil(radius)


def _cell_inputs(directory, box, create, slots, download):
    base = None
    scans, sources, unavailable = {}, [], []
    for slot in slots:
        bands = []
        for band in (7, 13):
            info = create(slot, band)
            sources.append(info)
            seg = _read(directory, info, band, download)
            if seg:
                if base and (seg.projection, seg.first) != (base.projection, base.first):
                    raise ValueError('Scans do not share a projection and line origin')
                base = base or seg
            else:
                unavailable.append(info['name'])
            bands.append(seg)
        a, b = bands
        if not (a or b):
            # Do not manufacture an observation time for an absent scan.
            continue
        stamps = {line: (datetime.fromisoformat((a or b).timestamp(line)),
                         datetime.fromisoformat(b.timestamp(line)) if b else None)
                  for line in range(box[2], box[3]+1)}
        scans[slot] = stamps, _grid(bands, box)
    return base, scans, sources, unavailable


def replay_region(directory, *, day, download=False):
    if day:
        box, slots, create, reference = DAY_BOX, DAY_SLOTS, _day_source, DAY_REFERENCE
    else:
        box, slots, create, reference = archive.BOX, archive.SLOTS, archive.source, archive.REFERENCE
    base, scans, sources, unavailable = _cell_inputs(directory, box, create, slots, download)
    counts = {slot: Counter() for slot in slots}
    first, series = None, []
    if base:
        for y in range(box[2], box[3]+1):
            for x in range(box[0], box[1]+1):
                lat, lon, radius = _geometry(base, x, y)
                frames = assess_series(ThermalSample(
                    satellite='Himawari-8', pixel=(x, y), observed_at=stamps[y][0],
                    observed13_at=stamps[y][1], latitude=lat, longitude=lon,
                    uncertainty_m=radius, grid=grid, satellite_longitude=base.projection[0])
                    for stamps, grid in scans.values())
                for slot, item in zip(scans, frames, strict=True):
                    count = counts[slot]
                    count[item['quality']] += 1
                    count['absolute'] += int(item['absolute_candidate'])
                    count['hot'] += int(item['anomaly'] is True)
                    count['persistent'] += int(item['persistent'])
                    if item['persistent']:
                        # Only the first time of reaching persistence selects a
                        # reference trace. Tie-break by source column/line.
                        order = item['observed_at'], x, y
                        if first is None or order < first:
                            first = order
                            series = frames
    missing = [slot for slot in slots if slot not in scans]
    return dict(reference=reference, box=box, sources=sources, missing=unavailable,
                scans={k:dict(v) if k not in missing else None for k,v in counts.items()},
                first_persistent=list(first) if first else None,
                observations=[attributes(frame) for frame in series])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', type=Path, required=True)
    parser.add_argument('--day', type=Path, required=True)
    parser.add_argument('--download', action='store_true')
    args = parser.parse_args()
    rows = {key:replay_region(path, day=day, download=args.download)
            for key,day,path in [('night',False,args.archive),('day',True,args.day)]}
    print(json.dumps(rows, ensure_ascii=False, allow_nan=False))


if __name__ == '__main__':
    main()

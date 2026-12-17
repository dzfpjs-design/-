"""Diagnose the fixed night match. Extra time steps never enter its score."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

from generic_agents.fire_thermal import (
    ThermalSample, _background, _illumination, assess_series, distance_m,
)
from scripts.fire_satellite_match import (
    AHI, CASES, DIGESTS, _firms, _store, grid_cell, replay, select,
)

SLOTS = ('1240', '1250', '1300', '1310', '1320')
EXTRA = {
    'HS_H08_20191230_1310_B07_FLDK_R20_S0910.DAT.bz2':
        'c377e6d62257233ba4c53402840b84d7b914dec64d3346c6c289f37df4fc20cd',
    'HS_H08_20191230_1310_B13_FLDK_R20_S0910.DAT.bz2':
        'f801dce7156e1f21211a3408a1e8b7dbfdc2ae8e7ed178940b9cd611356dc684',
    'HS_H08_20191230_1320_B07_FLDK_R20_S0910.DAT.bz2':
        'd5a62beab35ce9085b39164f5e6870238b6c16d5f59939dd53b992bd39ef8cc2',
    'HS_H08_20191230_1320_B13_FLDK_R20_S0910.DAT.bz2':
        '64efa9441570cfca676313f286bac761144991311efcb2b60ec37b48a93ef5a9',
}


def _reference(rows, projection, cells):
    found = defaultdict(list)
    for row in rows:
        if (row[5] != '2019-12-30' or not '1310' <= row[6] <= '1311' or row[7] != 'Terra'
                or row[14] != '0' or not 30 <= float(row[9]) <= 100):
            continue
        lat, lon = float(row[0]), float(row[1])
        pixel = grid_cell(projection.projection, lat, lon)
        if pixel in cells:
            centre = projection.coordinates(*pixel)
            found[pixel].append(dict(latitude=lat, longitude=lon, clock=row[6], confidence=int(row[9]),
                frp_mw=float(row[12]), t4_k=float(row[2]), t31_k=float(row[11]),
                scan_km=float(row[3]), track_km=float(row[4]),
                offset_m=round(distance_m(lat, lon, *centre), 2)))
    if any(len(found[p]) != len(v) for p, v in cells.items()):
        raise ValueError('诊断与主核验的火点数不一致')
    return found


def _details(sample, frame):
    # Reconstruct the already-applied gates. A failed assertion aborts the
    # diagnostic if the detector implementation and this trace diverge.
    sw, lw = sample.grid[sample.pixel]
    sun = _illumination(sample, sample.observed_at)[-1]
    if sun or frame['quality'] not in ('usable', 'suspect'):
        raise ValueError('夜间门槛诊断不适用于该时次')
    radius, count, (mid, spread), (gap, gap_spread) = _background(sample, 310)
    tests = dict(b07=(sw, 310.), delta=(sw-lw, 10.),
                 contrast=(sw-mid, max(8., 3.5*spread)),
                 delta_contrast=(sw-lw-gap, max(6., 3.5*gap_spread)))
    failed = [k for k, (value, minimum) in tests.items() if value < minimum]
    if bool(frame['anomaly']) != (not failed):
        raise ValueError('诊断与原判读条件不一致')
    return dict(failed=failed, count=count, radius=radius, tests_k={
        k: dict(value=round(a, 4), minimum=round(b, 4)) for k, (a, b) in tests.items()})


def diagnose(directory, download=False):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    day, box, _ = CASES[0]
    def source(slot, band):
        name = f'HS_H08_20191230_{slot}_B{band:02}_FLDK_R20_S0910.DAT.bz2'
        return dict(name=name, url=f'{AHI}/2019/12/30/{slot}/{name}', sha256=(DIGESTS | EXTRA)[name])
    base, scans, _, missing = replay._cell_inputs(directory, box, source, SLOTS, download)
    if missing:
        raise FileNotFoundError(missing[0])
    rows = _firms(directory, 'modis_2019_Australia.csv', download)
    cells, _ = select(rows, day, 'Terra', '1310', '1311', base.projection, box)
    if not cells:
        raise ValueError('未找到 Terra 对照')
    refs = _reference(rows, base, cells)
    segments = [replay._read(directory, source('1300', b), b, False) for b in (7, 13)]
    detections = {slot: set() for slot in SLOTS}
    traces = []
    for y in range(box[2], box[3]+1):
        for x in range(box[0], box[1]+1):
            lat, lon, radius = replay._geometry(base, x, y)
            inputs = [ThermalSample(
                satellite='Himawari-8', pixel=(x, y), observed_at=stamps[y][0],
                observed13_at=stamps[y][1], latitude=lat, longitude=lon,
                uncertainty_m=radius, grid=grid, satellite_longitude=base.projection[0])
                for stamps, grid in scans.values()]
            frames = assess_series(inputs)
            for slot, frame in zip(SLOTS, frames, strict=True):
                if frame['anomaly'] is True:
                    detections[slot].add((x, y))
            if (x, y) not in cells:
                continue
            dn = [seg.value(x, y)[0] for seg in segments]
            traces.append(dict(x=x, y=y, latitude=lat, longitude=lon, radius_m=radius, dn=dn,
                reference=refs[x, y], diagnostic=_details(inputs[2], frames[2]),
                b13_utc=inputs[2].observed13_at.isoformat(),
                frames=[{k: f[k] for k in ('observed_at', 'quality', 'bt07_k', 'bt13_k', 'anomaly')}
                        for f in frames]))
    keys = ('b07', 'delta', 'contrast', 'delta_contrast')
    failure = Counter(key for t in traces for key in t['diagnostic']['failed'])
    high = [p for p in cells if any(r['confidence'] >= 80 for r in refs[p])]
    summary = dict(cells=len(cells), high_cells=len(high),
        high_records=sum(r['confidence'] >= 80 for rows in refs.values() for r in rows),
        dn_ranges=[[min(t['dn'][b] for t in traces), max(t['dn'][b] for t in traces),
                    2**s.calibration[2]-1] for b, s in enumerate(segments)],
        failed={k: failure[k] for k in keys}, spatial={})
    for slot, hot in detections.items():
        # For diagnosis only. These counts cannot replace the frozen cell score.
        def nearby(cell, radius):
            return any(max(abs(cell[0]-x), abs(cell[1]-y)) <= radius for x, y in hot)
        summary['spatial'][slot] = dict(region=len(hot), matched=sum(p in hot for p in cells),
            near1=sum(nearby(p, 1) for p in cells), near3=sum(nearby(p, 3) for p in cells))
    return dict(summary=summary, details=traces)


def main():
    parser = argparse.ArgumentParser(description='诊断 Terra 夜间对照的漏检原因')
    parser.add_argument('directory', type=Path)
    parser.add_argument('--download', action='store_true')
    opts = parser.parse_args()
    report = diagnose(opts.directory, opts.download)
    raw = json.dumps(report, allow_nan=False, sort_keys=True, separators=(',', ':')).encode()
    _store(opts.directory / 'night-diagnosis.json', raw)
    print(report['summary'])


if __name__ == '__main__':
    main()

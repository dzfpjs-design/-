"""Inspect the next scan without changing any original match or forecast."""
import argparse
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
from statistics import median

from scripts import fire_weak_eval as prior
from scripts.fire_satellite_match import AHI, _store

FOLLOW = {'2019-12-29': '1230', '2020-01-02': '1520'}
HASHES = {
    'HS_H08_20191229_1230_B07_FLDK_R20_S0910.DAT.bz2':
        '25b62d1e8ba94015dd0bbb0cad2c2816d292d2a58a3261c19e2a57777d1f90cb',
    'HS_H08_20191229_1230_B13_FLDK_R20_S0910.DAT.bz2':
        '2d70f0e71e5e078417507f83d30792d952689f383decd13dc640275d56ce8e23',
    'HS_H08_20200102_1520_B07_FLDK_R20_S0910.DAT.bz2':
        '0dab254b4c302359ebd70e68100cf5f8a1ccf24da38d73bf2b4d91f315530988',
    'HS_H08_20200102_1520_B13_FLDK_R20_S0910.DAT.bz2':
        'e421c993ea2846acc8d4d648a1ae2774b2ee562884e12b7dc69536b47bfbd323',
}


def compare(rows):
    missing = [r for r in rows if not r['alert']]
    return dict(count=len(rows), detected=len(rows)-len(missing),
                median_local_sw_k=round(median(r['local_sw'] for r in rows), 3) if rows else None,
                missed_with_adjacent=sum(r['adjacent_alert'] for r in missing),
                missed_above_310_before=sum(any(p and p[0] >= 310 for p in r['history'][:-1]) for r in missing),
                missed_above_310_after=sum((r['next_b07'] or 0) >= 310 for r in missing),
                missed_hot_after=sum(r['next_alert'] for r in missing),
                missed_clear_both=sum(r['flag'] == 0 and r['mask'] in (0, 1)
                                      and r['fraction'] is not None and r['fraction'] <= 20 for r in missing))


def run(directory, download=False):
    archive = directory / '延后复测'
    archive.mkdir(mode=0o700, parents=True, exist_ok=True)
    prior_data = json.loads((directory / 'audit.json').read_bytes())['rows']
    samples = []
    for day, slot in FOLLOW.items():
        def source(s, band):
            name = f"HS_H08_{day.replace('-', '')}_{s}_B{band:02}_FLDK_R20_S0910.DAT.bz2"
            url = f"{AHI}/{day.replace('-', '/')}/{s}/{name}"
            return dict(name=name, url=url, sha256=HASHES[name])
        projection, scans, _, missing = prior.replay._cell_inputs(archive, prior.AREA, source, [slot], download)
        if missing:
            raise FileNotFoundError(missing[0])
        for row in prior_data[day]:
            frame = prior._frame(projection, scans[slot], row['x'], row['y'])
            elapsed = (datetime.fromisoformat(frame['observed_at'])-datetime.fromisoformat(row['utc'])).total_seconds()
            if abs(elapsed-600) > 60:
                raise ValueError('后续观测时间不匹配')
            samples.append(dict(row, next_at=frame['observed_at'], next_alert=frame['anomaly'] is True,
                                next_b07=frame['bt07_k'], next_quality=frame['quality']))
    bins = dict(all=samples, early=[r for r in samples if r['seconds'] < 0],
                late=[r for r in samples if r['seconds'] >= 0],
                low=[r for r in samples if r['frp'] < 10], mid=[r for r in samples if 10 <= r['frp'] < 30],
                high=[r for r in samples if r['frp'] >= 30])
    return dict(strata={k: compare(rows) for k, rows in bins.items()}, samples=samples)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='同格后续观测与漏检条件核验')
    parser.add_argument('directory', type=Path)
    parser.add_argument('--download', action='store_true')
    args = parser.parse_args()
    data = run(args.directory, args.download)
    _store(args.directory / 'following.json', json.dumps(data, sort_keys=True, allow_nan=False).encode())
    print(data['strata']['all'])

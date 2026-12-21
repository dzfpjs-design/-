"""Standalone retrospective viewer for the frozen paired H09 study. Read-only, offline."""
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import struct
import sys

from generic_agents.fire_hsd import HSDValidationError, segment_number, thermal_sample
from scripts import fire_nsw_compare as study
from scripts.fire_h09_point_score import _read
from scripts.fire_nsw_archive import directory, require
from scripts.fire_occurrence_source import digest, verified_json

RECIPE = "59e606834b2a17107a65b89e0ab72fd4a65c7b070056af36afd9cbed96526750"
HANDOVER = '3f8d82d4f5f3652206639b83f9994a0c3889b86948b163910ee2a7a01fddf71c'
RESULTS = {
    "later": "5dc50223b83536fce596122e9e121862df61c59ee494d7e094dc48fcb8642688",
    "development": "5884e561625ba56734b99b52880c93fb966d3bc927aada04af6a5fd9974251e0",
}


def paired_grid(path, when, point, report):
    """Read native cells. Keep segment edges and invalid instrument counts blank."""
    segment = segment_number(*point)
    try:
        bands = [_read(path, when, segment, b) for b in (7, 13)]
        sample = thermal_sample(*bands, when, 'Himawari-9', *point)
    except (OSError, HSDValidationError, ArithmeticError, struct.error) as exc:
        require(report['pixel'] is None, "Previously decoded observation unavailable")
        return dict(error=report['reason'] if isinstance(exc, OSError) else str(exc))
    require(list(sample.pixel) == report['pixel'] and sample.observed_at.isoformat() == report['observed_at']
            and sample.observed13_at.isoformat() == report['observed13_at'], "Observation mismatch")
    x, y = sample.pixel
    value = sample.grid.get((x,y))
    if report['bt07_k'] is not None:
        require(value and all(abs(a-b)<0.001 for a,b in zip(value,(report['bt07_k'],report['bt13_k']))),
                "Central temperature mismatch")
    cells = (sample.grid.get((i,j)) for j in range(y-10,y+11) for i in range(x-10,x+11))
    return dict(grid=[None if v is None else [round(k*100) for k in v] for v in cells])


def extract(job):
    path, (slot, point), record = job
    at = datetime.fromisoformat(slot)
    frames = {}
    for key, offset in zip(('previous','current'),study.archive.OFFSETS,strict=True):
        row = record[key]
        frames[key] = row | paired_grid(path,at+timedelta(minutes=offset),point,row)
    return record['key'], frames


def panels(root, part):
    path = root/part
    report = verified_json(path/'comparison.json',RESULTS[part])
    data = verified_json(path/'predictions.json',report['prediction'])
    require(data['recipe'] == RECIPE and data['part'] == part and not report['field_evidence']
            and not report['acceptance'], "Unexpected review contract")
    study.archive.checked_files(root,part,data['files'])
    points = study.samples(root,part)
    rows = report['outcomes']
    require(points.keys() == data['records'].keys() == {r['key'] for r in rows}
            and len(points)==len(rows), "Incomplete set")
    cases = {v['id']:v for v in study.archive.samples(root,part)}
    with ProcessPoolExecutor(4) as pool:
        jobs = [(path,point,data['records'][key]) for key,point in points.items()]
        images = dict(pool.map(extract,jobs,chunksize=2))
    for row in rows:
        item = cases[row['event']]
        point = item['control'] if row['tag']=='control' else item
        yield row | dict(name=item['name'],frp=item['frp'],lat=point['lat'],lon=point['lon'],
                         pixel=point['pixel'],**images[row['key']])


def supplement(root, records):
    original = {r['key']:r for r in records}
    require(len(original) == len(records), "Overlapping observation keys")
    combined = [r | dict(part='development' if r['season']==202324 else 'later') for r in records]
    extra = verified_json(root/'handover'/'results.json',HANDOVER)
    require(extra['comparison']==RESULTS['later'] and not extra['acceptance']
            and not extra['field_evidence'] and extra['recipe']==RECIPE, "Unrelated handover")
    for row in extra['outcomes']:
        prior = original.pop(row['key'])
        require(prior['quality']=='missing' and prior['season']==202526 and
                all(row[k]==prior[k] for k in ('event','tag','slot','polar')), "Replacement outside gap")
        combined.append(prior | row | dict(part='backup',key='H08-'+row['key']))
    return combined


def render(records):
    data = json.dumps(records,ensure_ascii=False,allow_nan=False,separators=(',',':')).replace('<',r'\u003c')
    template = Path(__file__).with_suffix('.html').read_text(encoding='utf-8')
    require(template.count('@@OBSERVATIONS@@') == 1, "Invalid template")
    return template.replace('@@OBSERVATIONS@@',data)


def build(root, target):
    verified_json(root/'rules.json', RECIPE)
    require(target.suffix == '.html' and not target.exists() and not target.is_symlink(), "Use a new HTML file")
    directory(target.parent)
    records = []
    for part in RESULTS:
        records.extend(panels(root,part))
        print(part,len(records),flush=True)
    page = render(supplement(root, records)).encode()
    with target.open('xb') as stream:
        stream.write(page)
    print(digest(page))


if __name__ == '__main__':
    os.umask(0o077)
    build(directory(sys.argv[1]),Path(sys.argv[2]))

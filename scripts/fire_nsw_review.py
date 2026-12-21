"""Read-only satellite comparisons with an optional, same-scan cloud layer."""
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


def _unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), 'Duplicate key in cloud observations')
    return result


def load_masks(path, expected):
    """Verify before extracting expensive image panels; never pass arbitrary metadata to the page."""
    raw = path.read_bytes()
    require(digest(raw) == expected, 'Source changed: ' + path.name)
    data = json.loads(raw, object_pairs_hook=_unique)
    require(isinstance(data, dict) and data.get('acceptance') is False and data.get('field_evidence') is False
            and data.get('comparison') == RESULTS['later'] and data.get('handover') == HANDOVER,
            'Unexpected cloud study')
    masks = data.get('records')
    require(isinstance(masks, dict) and len(masks) == 319, 'Incomplete cloud observations')
    return masks


def annotate(records, masks):
    """Attach only the current pixel's cloud conditions. All detector outputs stay intact."""
    expected = {r['key']: r for r in records if r['part'] in ('later','backup') and r['eligible'] is True}
    require(len({r['key'] for r in records}) == len(records) and masks.keys() == expected.keys(),
            'Unmatched cloud observations')
    layer = {}
    for key, item in masks.items():
        row = expected[key]
        require(isinstance(item, dict) and item.get('slot') == row['slot']
                and type(item.get('satellite')) is int and item['satellite'] == (8 if row['part']=='backup' else 9),
                'Cloud scan or satellite mismatch')
        require({'mask','flag','probability','lag_s'} <= item.keys(), 'Missing cloud fields')
        mask, flag, prob, lag = (item[k] for k in ('mask','flag','probability','lag_s'))
        require(mask in ('clear','probably_clear','probably_cloudy','cloudy','unknown')
                and (lag is None or (type(lag) is int and lag >= 0))
                and ((flag is None and mask == 'unknown') or (type(flag) is int and 0 <= flag <= 6))
                and (prob is None if mask == 'unknown' else type(prob) in (int,float) and 0 <= prob <= 1),
                'Invalid cloud observation')
        layer[key] = dict(mask=mask, flag=flag, probability=prob, lag_s=lag)
    return [r | dict(cloud=layer[r['key']]) if r['key'] in layer else r for r in records]


def render(records):
    data = json.dumps(records,ensure_ascii=False,allow_nan=False,separators=(',',':')).replace('<',r'\u003c')
    template = Path(__file__).with_suffix('.html').read_text(encoding='utf-8')
    require(template.count('@@OBSERVATIONS@@') == 1, "Invalid template")
    return template.replace('@@OBSERVATIONS@@',data)


def build(root, target, mask_file=None, mask_sha256=None, surface=None):
    verified_json(root/'rules.json', RECIPE)
    require(target.suffix == '.html' and not target.exists() and not target.is_symlink(), "Use a new HTML file")
    require((mask_file is None) == (mask_sha256 is None), 'Supply both cloud file and SHA256')
    masks = load_masks(mask_file, mask_sha256) if mask_file is not None else None
    directory(target.parent)
    records = []
    for part in RESULTS:
        records.extend(panels(root,part))
        print(part,len(records),flush=True)
    combined = supplement(root, records)
    if masks is not None:
        combined = annotate(combined,masks)
    if surface is not None:
        from scripts.fire_nsw_surface_review import layers
        combined = list(layers(surface,combined,mask_sha256))
    page = render(combined).encode()
    with target.open('xb') as stream:
        stream.write(page)
    print(digest(page))


if __name__ == '__main__':
    os.umask(0o077)
    if len(sys.argv) not in (3, 5, 6):
        raise SystemExit('Usage: fire_nsw_review ROOT OUTPUT.html [MASKS.json SHA256 [SURFACE]]')
    options = (Path(sys.argv[3]),sys.argv[4]) if len(sys.argv)>=5 else ()
    if len(sys.argv)==6:
        options += (Path(sys.argv[5]),)
    build(directory(sys.argv[1]),Path(sys.argv[2]),*options)

"""Localization against mask centers or archival boxes and non-fire prompt burden."""
from collections import Counter, defaultdict
import json
from pathlib import Path
import sys

from scripts import fire_position_comparison as p, fire_vn_source as vn, fire_track_score as track
from scripts.fire_feature_maps import checked, digest, seal
from scripts.fire_fresh_source import require

PROPOSALS = 'ab91d359eaf1c79db90bc5ad8457d0fbdf076d085713921729586fb943963e78'
METHODS = ('small', 'unrestricted', 'spatial', 'temporal')


def aggregate(rows):
    totals = {}
    for k in ('baseline', *METHODS):
        counter = Counter()
        windows, hit_windows = set(), set()
        for v in rows:
            meta = v['meta']
            key = (meta['group'], meta.get('window'))
            windows.add(key)
            if v['status'] not in ('valid', 'stress'):
                counter['unscored'] += 1
                continue
            if k == 'baseline' and v['alerted'] is None:
                counter['unavailable'] += 1
                continue
            box = v['baseline'] if k == 'baseline' else v['choices'][k]
            counter['images'] += 1
            if box is None:
                continue
            counter['proposed'] += 1
            if v['alerted'] is False:
                counter['extra'] += 1
            if v['status'] == 'stress':
                continue
            if v['matched'][k]:
                counter['hit'] += 1
                hit_windows.add(key)
                counter['extra_hit'] += int(v['alerted'] is False)
            else:
                counter['off'] += 1
        if counter['images'] and any(v['status'] == 'valid' for v in rows):
            counter.update(blocks=len(windows), blocks_hit=len(hit_windows))
        totals[k] = dict(counter)
    return totals


def masks(root, key, entries):
    sources = dict(vn=(vn, p.VN_SOURCE), au=(p.au.aus, p.au.trial.SOURCE),
                   th=(p.thai.run.th, p.thai.run.SOURCE))
    module, pin = sources[key]
    for row, (identity, raw) in zip(entries, module.masks(root, pin), strict=True):
        meta = row['meta']
        require(identity == meta['id'], 'Unpaired mask')
        size = p.au.trial.FULL[2:] if key == 'au' else (meta['width'], meta['height'])
        layer, status = p.thai.annotation(raw, size)
        hits = {}
        if status == 'valid':
            for name, box in dict(baseline=row['baseline'], **row['choices']).items():
                hits[name] = p.au.compare(layer, box)['centered']
        yield dict(row, status=status, matched=hits)


def archive(root, entries):
    frames, _, pairs = track.load(root)
    positions = defaultdict(dict)
    hits = []
    for row in entries:
        key = row['meta']['id']
        item = frames.pop(key)
        require(item['stamp'] == row['meta']['stamp'] and item['group'] == row['meta']['group'],
                'Unpaired frame clock')
        matched = {}
        for k, box in dict(baseline=row['baseline'], **row['choices']).items():
            associations = track.match(item['boxes'], [] if box is None else [dict(box=box, score=1)])
            positions[k][key] = {i: box for i in associations}
            matched[k] = bool(associations)
        hits.append(dict(row, status='valid', matched=matched, pool=item['pool']))
    require(not frames, 'Omitted archive images')
    return hits, {k: track.transitions(pairs, pos) for k, pos in positions.items()}


def evaluate(root, expected=PROPOSALS):
    out = root/p.batch.HOME
    raw = json.loads(checked(out/'positions.json', expected))
    spec = p.read(out/'comparison.json', raw['protocol'])
    require(spec == p.protocol(spec['new']), 'Wrong protocol')
    require(p.propose(root, spec['new']) == expected, 'Decisions differ')
    groups = raw['groups']
    data, transitions = archive(root, groups['archive'])
    samples = {'archive': data, 'concurrent': [v for v in data if v['pool'] == 'concurrent']}
    for name in ('au', 'th', 'vn'):
        examples = list(masks(root, name, groups[name]))
        if name == 'au':
            for tag in ('main', 'supplement'):
                samples[tag] = [v for v in examples if v['meta']['cohort'] == tag]
        else:
            samples[name] = examples
        if name == 'vn':
            for field in ('camera', 'group'):
                for tag in sorted({v['meta'][field] for v in examples}):
                    samples[tag] = [v for v in examples if v['meta'][field] == tag]
    for name in ('controls', 'stress'):
        samples[name] = [dict(v, status='stress') for v in groups[name]]
        for kind in ('control', 'fog'):
            samples[name+'_'+kind] = [v for v in samples[name] if v['meta']['kind'] == kind]
    return dict(proposals=expected, audit=digest(Path(__file__).read_bytes()), transitions=transitions,
                comparable={k: sum(v['comparable'] for v in rows) for k, rows in groups.items()},
                results={name: aggregate(rows) for name, rows in samples.items()})


if __name__ == '__main__':
    root = Path(sys.argv[1])
    result = evaluate(root, *sys.argv[2:])
    print('audit', seal(root/p.batch.HOME/'position-report.json', result))
    print('columns: full, small, unrestricted, spatial, temporal (hits/proposals)')
    for key, row in result['results'].items():
        print(key, *(str(v.get('hit', '-'))+'/'+str(v.get('proposed', 0)) for v in row.values()))

"""Read-only, one H.264 reconstruction per opened still. No live or temporal alarm estimates."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re

from generic_agents.fire_video_quality import supported
from generic_agents.smoke_sequence import _aligned, _box, _unit
from scripts import fire_exposure_pair as pair, fire_rtdetr_score as score
from scripts.fire_blind_infer import check, digest, freeze
from scripts.fire_blind_server import private_folder
from scripts.fire_rtdetr_private import verified

INDEX = 'ad18f0bbc0c197981f15fc5e8d29149c2b5843b175bac455f63f0cd26f96b39b'
FIRST = 'f9219888bf04d28e7f3464871c4fbe2134502f2ddff906b149de0c82688f2c62'
DETAIL = ('high', 'native', 'larger')
METHODS = ('primary', 'existing', *DETAIL)
BASE_FIELDS = {'key', 'normal', 'packet', 'primary', 'secondary', 'request', 'size'}
EXTRA_FIELDS = {'extra', *DETAIL, *(k+'_sha' for k in DETAIL)}


def head(value):
    check(isinstance(value, list) and len(value) == 2 and _unit(value[0])
          and (value[1] is None or _box(value[1])), 'Invalid detector result')
    return value


def choices(row):
    p, a = head(row['primary'])
    if .1 <= p < .4:
        s, b = head(row['secondary'])
    else:
        check(row['secondary'] is None, 'Unexpected second detector')
        s, b = 0, None
    kind = pair.request(p, a, s, b)
    check(row['request'] == kind and set(row) == (BASE_FIELDS | EXTRA_FIELDS if kind else BASE_FIELDS),
          'Wrong request or detail fields')
    check(type(row['size']) is int and 0 < row['size'] <= 1 << 20)
    for field in ('key', 'normal', 'packet', *(k+'_sha' for k in DETAIL if kind)):
        check(re.fullmatch('[0-9a-f]{64}', row[field]), 'Invalid image digest')
    check(p < .5 or _box(a), 'Primary alarm without location')
    primary = a if p >= .5 else None
    out = dict.fromkeys(METHODS, primary)
    if kind:
        check(type(row['extra']) is int and 0 < row['extra'] <= 12 << 20
              and (row['larger'] is None) == (row['extra'] > 1 << 20), 'Wrong JPEG limit')
        for method in DETAIL:
            if row[method] is None:
                continue
            q, box = head(row[method])
            if kind == 'existing' and method == 'high':
                if supported(dict(primary=p, box=a), dict(primary=q, box=box)):
                    out.update(dict.fromkeys(('existing', *DETAIL), box))
            elif kind == 'small' and q >= .5 and box and _aligned(a, box, .5):
                out[method] = box
    return out


def receipts(out, population):
    from scripts.fire_bench import PRIMARY, SECONDARY
    from scripts.fire_gateway_keyframes import OPTIONS
    index = json.loads(verified(out/'index.json', INDEX))
    plan = json.loads(verified(out/'plan.json', index['plan']))
    expected = dict(protocol='opened_same_exposure_v1', input=digest(population),
                    code=sha256(Path(pair.__file__).read_bytes()).hexdigest(),
                    opencv='5.0.0', runtime='1.31.0', models=[PRIMARY, SECONDARY], keyframe=OPTIONS,
                    training=False, acceptance=False, field_evidence=False)
    check(plan == expected and digest(plan) == index['plan'], 'Different inference plan')
    keys = [r[0] for r in population]
    check(len(keys) == len(set(keys)) == 4767 and index['images'].keys() == set(keys),
          'Changed original cohort')
    early = json.loads(verified(out/'first.json', FIRST))
    check(early == dict(plan=index['plan'], images={k: index['images'][k] for k in keys[:49]}),
          'Early receipt not retained')
    return index


def checkpoint(out, index, key, thumbnail):
    raw = verified(out/'rows'/(key+'.json'), index['images'][key])
    saved = json.loads(raw)
    item = saved['row']
    value = item['values']
    check(digest(item) == saved['sha'] and item['plan'] == index['plan']
          and value['key'] == key and (thumbnail is None or thumbnail == value['normal']),
          'Detached output')
    return value


def load(root, out):
    from scripts import fire_area_match_score as gateway, fire_auxiliary_score as archive
    population = pair.population(root)
    index = receipts(out, population)
    events, days = archive.join(root)
    daily = [r for r in days if r['part'] in ('watch', 'clear')]
    original = {r['key']: r for r in events+daily}
    frames, _, baseline, _ = gateway.load(root)
    check(len(events) == 1887 and len(daily) == 2880 and len(original) == 4767)
    first = {r['key'] for r in events if r['truth'] and score.early(r)}
    check(len(first) == 49 and first == {k for k, _, _ in population[:49]}, 'Changed first minute')
    rows = []
    for key, filename, thumbnail in population:
        r = original[key]
        check(r['file'] == filename and (root/filename).resolve().is_relative_to(root))
        verified(root/filename, key)
        row = checkpoint(out, index, key, thumbnail)
        options = choices(row)
        truth = r.get('truth', [])
        check(bool(truth) == (thumbnail is not None) == (key in frames), 'Unpaired annotations')
        if truth:
            label = frames[key]
            check((r['group'], r['stamp'], truth) == (label['group'], label['stamp'], label['boxes']),
                  'Detached time or location')
            prior = baseline[key]
            check(bool(prior) == bool(options['primary']) and
                  (not prior or max(abs(x-y) for x, y in zip(prior[0]['box'], options['primary'])) < 1e-6),
                  'Primary alarm disagrees with historical gateway')
        rows.append(dict(key=key, part=r['part'], group=r['group'], stamp=r['stamp'], t=r.get('t'),
                         truth=truth, kind=r.get('kind', 'watchday'), choices=options,
                         request=row['request'], oversize=row.get('extra', 0) > 1 << 20))
    return rows, dict(index=INDEX, first=FIRST, plan=index['plan'], labels=archive.archive.TIMELINE,
                      originals=archive.FRAMES, gateway=gateway.ARCHIVE)


def groups(rows):
    return {(r['part'], r['group']) for r in rows}


def partitions(rows):
    return dict(all=rows, marked=[r for r in rows if r['truth']],
                minute=[r for r in rows if r['truth'] and score.early(r)],
                pre=[r for r in rows if r['kind'] == 'pre_onset'],
                unmarked=[r for r in rows if r['kind'] not in ('watchday', 'pre_onset') and not r['truth']],
                day=[r for r in rows if r['kind'] == 'watchday'])


def counts(rows):
    return dict(frames=len(rows), groups=len(groups(rows)))


def additions(rows, method, prior):
    before = [r for r in rows if r['choices'][prior]]
    check(all(r['choices'][method] == r['choices'][prior] for r in before), 'Prior location displaced')
    extra = [r for r in rows if r['choices'][method] and not r['choices'][prior]]
    located = [r for r in extra if score.hit(r, method)]
    return dict(**counts(extra), new_groups=len(groups(extra) - groups(before)),
                located_frames=len(located), new_located_groups=len(
                    groups(located) - groups(r for r in before if score.hit(r, prior))))


def compare(rows):
    parts = partitions(rows)
    requests = {}
    for kind in ('existing', 'small'):
        requested = [r for r in rows if r['request'] == kind]
        requests[kind] = {k: counts(v) for k, v in partitions(requested).items()}
        requests[kind]['larger_over_1MiB'] = counts([r for r in requested if r['oversize']])
    results = {}
    for method in METHODS:
        metrics = score.measures(rows, method, full_clock=True)
        if method != 'primary':
            prior = 'primary' if method == 'existing' else 'existing'
            metrics['relative_to'] = prior
            metrics['additional_responses'] = {k: additions(v, method, prior) for k, v in parts.items()}
        results[method] = metrics
    return dict(population={k: counts(v) for k, v in parts.items()}, requests=requests, methods=results)


def run(root, out):
    root, out = root.resolve(), out.absolute()
    check(out == out.resolve() and out.is_relative_to(root))
    private_folder(out)
    private_folder(out/'rows')
    rows, pins = load(root, out)
    report = compare(rows)
    check(report['population']['minute'] == dict(frames=49, groups=28)
          and report['population']['marked'] == dict(frames=450, groups=50)
          and report['population']['pre']['frames'] == 1332
          and report['population']['day']['frames'] == 2880, 'Changed denominators')
    return freeze(out/'comparison.json', dict(
        protocol='opened_same_exposure_score_v1', pins=pins, **report,
        single_frame_estimate=True, threshold=.5, iou=.5, workload_only=['day', 'pre', 'unmarked'],
        training=False, acceptance=False, field_evidence=False, deployment=False))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('out', type=Path)
    args = parser.parse_args()
    print(run(args.root, args.out))

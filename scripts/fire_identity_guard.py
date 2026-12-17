"""Offline identity audit for the historical camera benchmark. No detector invocation."""
import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from math import isfinite
import os
from pathlib import Path

from scripts.fire_bench import MODELS, THRESHOLD
from scripts.fire_bench_report import replay_inputs

METHODS = (*MODELS, 'vit_top1')
SPLITS = ('manifest', 'development', 'holdout')
MANIFESTS = {
    'manifest': '077ddd51451e46090a10d84e663bd901bb9d3d5112c6c70eb109fcf30d3e93ba',
    'development': 'aae1b53d86f867cbef88b5c09c2a929d022be8b8c6ead0bfa943465ae4b43523',
    'holdout': '37325959a9dd0bd6cf1041cde6dd91bdab8e53d07894ede5ce79b9e3ed577054',
}
CROSS = '2abb8ed2da163b51c2aab9906911f129fcc0415f13265cdd40d48134db30d296'
ORIGINAL = '1657bafb420332bc53ece3542733778dbad59fdb3c5fb2f2b61d6224f4e2273e'
ELIGIBILITY = '69f1a3e46ebfc72bfdb4fc9fdd4d937f719767b157c56e60d97d952d2757d322'
SCORES = '9d7b0fecacc6b1482dd359a3ec3d1c7bb1b2d11191f5432f1d2a907ec3643fda'
# Each protocol seals both fitting and checkpoint selection manifests.
VERSIONS = {
    'net1': ('83a49ff53f70855d334c33b53e7ac8b7f88510dfe8c817a8f3b473683f9ff09a',
             'f7f9eb15233370544bdeb78d5936457bcda456772197ec1c04fad7708c142f67'),
    'fine1': ('2789e3e092aeb58497daae53b5083ca5ea36d2a574c2c341d64420024bb66b87',
              '7f5ed876aeac6830b27e832f91ac43819ed205492ed9733028c3a7c7b5549896'),
}


def checked(path, expected):
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != expected:
        raise ValueError('Changed identity audit input: ' + path.name)
    return raw


def eligible_groups(path, split, version=None):
    """Load exactly one historical partition, optionally scoped to one training version."""
    if split not in SPLITS or (version is not None and version not in VERSIONS):
        raise ValueError('Unrecognized split or training version')
    rows = json.loads(checked(Path(path), ELIGIBILITY))['rows']
    return frozenset(r['group'] for r in rows if r['split'] == split and
                     (r if version is None else r['by_version'][version])['eligible'])


def inputs(rows, version, role):
    if version not in VERSIONS or role not in ('train', 'valid') or not rows:
        raise ValueError('Unknown or empty training partition')
    for r in rows:
        if r['split'] != role or r['event'] != r['group'][:8]:
            raise ValueError('Wrong source partition')
        for side in (('current', 'reference') if version == 'net1' else ('history',)):
            item = r if side == 'history' else r[side]
            yield dict(group=r['group'], view=r['group'].rsplit('_', 1)[1],
                       digest=item['digest'], stamp=item['stamp'], file=item['file'], side=side)


def identity_index(records):
    index = defaultdict(set)
    for r in records:
        if not r['view'] or type(r['stamp']) is not int or not r['digest']:
            raise ValueError('Missing image identity')
        index['digest'].add(r['digest'])
        index['exposure'].add((r['view'], r['stamp']))
        index['scene'].add((r['group'][:8], r['view']))
        index['date'].add(r['group'][:8])
    return index


def training(root, verify_frame):
    folder = root / '烟羽专用训练'
    indexes, versions = {}, {}
    for version, (protocol_pin, selected_pin) in VERSIONS.items():
        protocol = json.loads(checked(folder / version / 'protocol.json', protocol_pin))
        selected = json.loads(checked(folder / version / 'selected.json', selected_pin))
        checked(folder / version / selected['file'], selected['sha256'])
        sources = {}
        versions[version] = dict(weights=selected['sha256'], protocol=protocol_pin, sources=sources)
        indexes[version] = {}
        for role in ('train', 'valid'):
            source = folder / 'history' if version == 'fine1' else folder
            pin = protocol['inputs'][role]
            samples = json.loads(checked(source / (role + '.json'), pin))
            records = list(inputs(samples, version, role))
            for r in records:
                verify_frame(r['file'], r['digest'])
            idx = identity_index(records)
            indexes[version][role] = idx
            sources[role] = dict(pin=pin, samples=len(samples), files=len(idx['digest']),
                                 exposures=len(idx['exposure']), dates=len(idx['date']))
    return indexes, versions


def overlaps(frames, index):
    # Count distinct benchmark frames, including matches to a training reference.
    counts = Counter()
    for r in frames:
        if r['sha256'] in index['digest']:
            counts['digest'] += 1
        if (r['view'], r['timestamp']) in index['exposure']:
            counts['exposure'] += 1
        if (r['group'][:8], r['view']) in index['scene']:
            counts['scene'] += 1
        # Many different archive names are simply FIRE. Quarantine other views
        # from the same date as well, without asserting that they show one fire.
        if r['group'][:8] in index['date']:
            counts['date'] += 1
    return dict(counts)


def partition(views, groups, indexes):
    if not indexes or any(set(roles) != {'train', 'valid'} for roles in indexes.values()):
        raise ValueError('Incomplete self-training provenance')
    items = []
    for v in views:
        frames = groups.get(v['group'])
        if not frames or any((r['group'], r['fire_id'], r['view'], r['onset']) !=
                             (v['group'], v['fire'], v['view'], v['onset']) for r in frames):
            raise ValueError('Unexpected event or exposure clock')
        versions, reasons = {}, set()
        for version, roles in indexes.items():
            matches = {role: overlaps(frames, index) for role, index in roles.items()}
            versions[version] = dict(eligible=not any(matches.values()), **matches)
            for role, counts in matches.items():
                reasons.update(role + '_' + key for key in counts)
        items.append(dict(split=v['split'], group=v['group'], fire_id=v['fire'],
                          linked=v['linked'], eligible=not reasons, reasons=sorted(reasons),
                          by_version=versions))
    if (len(set(r['group'] for r in items)) != len(items)
            or len(set(r['fire_id'] for r in items)) != len(items)):
        raise ValueError('Duplicate benchmark group or incident')
    return items


def summarize(details, groups):
    selected = [d for d in details if d['group'] in groups]
    if len(selected) != len(groups) or len({d['group'] for d in selected}) != len(groups):
        raise ValueError('Missing or repeated first-minute result')
    output = dict(n=len(selected), methods={})
    for key in METHODS:
        pairs = [(d['prior'][key], d['seconds'][key]) for d in selected]
        counts = dict(prior=sum(p for p, _ in pairs))
        if any(type(p) is not bool or (t is not None and (not isfinite(t) or t < 0))
               for p, t in pairs):
            raise ValueError('Invalid prior flag or first response')
        for label in ('strict', 'inclusive'):
            hits = [p for p, t in pairs if t is not None and
                    (t < 60 or (label == 'inclusive' and t == 60))]
            counts[label] = dict(total=len(hits), with_prior=sum(hits), without_prior=len(hits)-sum(hits))
        counts['at_60'] = sum(t == 60 for _, t in pairs)
        output['methods'][key] = counts
    return output


def score(root, views, items, withheld):
    from scripts.fire_incident_score import TEMPORAL, cohort

    trial = root / '盲测/blind-v1'
    original = json.loads(checked(root / '事故核对/WFIGS-geo/responses-with-history.json', ORIGINAL))
    temporal = json.loads(checked(trial / 'temporal.json', TEMPORAL))
    predictions = list(replay_inputs(root / '样本库/manifest.json', trial))
    if set(temporal) != {r['sha256'] for r in predictions}:
        raise ValueError('Unpaired temporal results')
    groups = defaultdict(list)
    for r in predictions:
        if r['group'] + '/' + Path(r['file']).stem in withheld:
            continue
        r['prediction']['vit_top1'] = temporal[r['sha256']]
        groups[r['group']].append(r)
    all_views = [v for v in views if v['split'] == 'manifest']
    linked = [v for v in all_views if v['linked']]
    single = [v for v in linked if sum(p['candidate'] for p in v['potential']) == 1]
    allowed = {r['group'] for r in items if r['eligible']}
    output = {}
    for key, subset in (('all', all_views), ('consistent', linked), ('single', single)):
        legacy = cohort(subset, groups)
        if legacy != original[key]:
            raise ValueError('First-round scores or denominators changed')
        details = legacy['details']
        names = {d['group'] for d in details}
        output[key] = {}
        for scope, ids in (('original', names), ('screened', names & allowed)):
            metrics = summarize(details, ids)
            for label, interval in (('strict', range(60)), ('inclusive', range(61))):
                metrics[label + '_observed'] = sum(any(
                    r['truth'] == 1 and r['t'] in interval for r in groups[gid]) for gid in ids)
            output[key][scope] = metrics
    return output


def run(root):
    from scripts.fire_pair_data import LABELS, freeze

    base = root / '样本库'
    seen = set()

    def verify_frame(relative, pin):
        path = (base / relative).resolve()
        if (path, pin) not in seen:
            if not path.is_relative_to(base):
                raise ValueError('Image outside archive')
            checked(path, pin)
            seen.add((path, pin))

    def corrections(name):
        return set(checked(base / 'labels' / name, LABELS[name]).decode().split())

    excluded = corrections('anshumand-mislabeled_fires.txt')
    omit = corrections('anshumand-omit_mislabeled.txt')
    views = json.loads(checked(root / '事故核对/WFIGS-geo/crosscheck.json', CROSS))['views']
    groups = defaultdict(list)
    raw = {}
    for split, pin in MANIFESTS.items():
        for r in json.loads(checked(base / (split + '.json'), pin)):
            verify_frame(r['file'], r['sha256'])
            if r['group'] in excluded:
                continue
            if raw.setdefault(r['group'], split) != split or r['t'] != r['timestamp'] - r['onset']:
                raise ValueError('Split conflict or shifted clock')
            # Use every exposure for identity, even those omitted from scoring.
            groups[r['group']].append(r)
    if raw != {v['group']: v['split'] for v in views}:
        raise ValueError('Crosscheck membership differs from corrected archive')
    indexes, versions = training(root, verify_frame)
    items = partition(views, groups, indexes)
    eligibility = dict(schema=1, scope='historical_replay_only', manifests=MANIFESTS,
                       crosscheck=CROSS, versions=versions, rows=items)
    scores = score(root, views, items, omit)
    output = root / '事故核对/隔离审计'
    output.mkdir(mode=0o700, exist_ok=True)
    path = output / 'eligibility.json'
    reports = [(path, eligibility, ELIGIBILITY),
               (output / 'scores.json', dict(eligibility=ELIGIBILITY, reference=ORIGINAL,
                                             threshold=THRESHOLD, cohorts=scores), SCORES)]
    for target, data, pin in reports:
        # Match the archive writer exactly. Fail before publishing either artifact.
        raw = json.dumps(data, ensure_ascii=False, separators=(',', ':')).encode()
        if sha256(raw).hexdigest() != pin:
            raise ValueError('Reconstructed audit diverges from sealed results')
        if target.exists():
            checked(target, pin)
    for target, data, pin in reports:
        freeze(target, data)
        checked(target, pin)
    print(ELIGIBILITY)


if __name__ == '__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    run(parser.parse_args().root.resolve())

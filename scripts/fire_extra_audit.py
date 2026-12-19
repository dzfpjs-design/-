"""Join frozen scores to held-out clocks only after inference. Not a location claim."""
import argparse
from collections import defaultdict, deque
from itertools import groupby
from math import ceil
from pathlib import Path

from generic_agents.smoke_sequence import _aligned
from scripts.fire_extra_inputs import PLAN, days, material, read
from scripts.fire_extra_replay import PINS, batches, method
from scripts.fire_extra_rule import propose
from scripts.fire_feature_maps import checked, digest, seal
from scripts.fire_fresh_source import require

IDENTITY = '28350f6e863a8a487ec6e58df92599539e11107808e79d7e734105bf3b88f897'
SPLIT = '66474c121ad8854cf0c3c8df097f01b49a2b836246a8dec377d62155b9985d11'
REFERENCES = '4073ec84b8ea1270f2927d225da3a355706f82664b623deb67b27395555ddbd7'
TUNING = '3b8dfab566c32889bce665d8f0cfa2fc5e509d0d7a6676b176abc7484eb3a775'
FLAGS = ('alarm', 'second', 'third_hit', 'temporal', 'follow', 'existing', 'pair', 'cross',
         'screened', 'combined')


def add_flags(row):
    existing = bool(row['alarm'] or row['follow'] or row['weak'] or row['cue'])
    return dict(row, second=row['secondary'] >= .5, third_hit=row['third'] >= .5, existing=existing,
                combined=existing or row['screened'])


def verified(out, part, pin):
    base = out/'runs'/part
    index = read(base/'index.json', pin)
    require(read(base/'method.json', index['method']) == method(part), 'Unpinned inference method')
    results = []
    for i, (_, batch) in enumerate(batches(out/'encoded'/part, part)):
        filename = f'{i:03}.json'
        block = read(base/filename, index['blocks'][filename])
        require(block['protocol'] == index['method'], 'Wrong score protocol')
        for item, row in zip(batch, block['rows'], strict=True):
            require(all(row[k] == item[k] for k in ('stamp', 'key', 'stream')), 'Score mismatch')
            results.append(add_flags(row))
    require(len(index['blocks']) == i+1, 'Unexpected blocks')
    for _, series in groupby(results, key=lambda x: x['stream']):
        history = deque(maxlen=32)
        for row in series:
            require(all(row[k] == v for k, v in propose(row, history).items()), 'Invalid temporal decisions')
            history.append(row)
    return results


def join(out, results):
    plan, cross, split = read(out/'plan.json', PLAN), read(out/'official/identity.json', IDENTITY), read(
        out/'split.json', SPLIT)
    require(cross['plan'] == split['plan'] == PLAN, 'Unexpected source plan')
    grouped = {key: list(group) for key, group in groupby(results, key=lambda x: x['stream'])}
    views = []
    for series in plan['selected']:
        group = series['group']
        status = cross['views'][group]
        rows = grouped.pop(digest(group.encode()))
        require(series['zero'] == status['zero'], 'Clock mismatch')
        for ref, row in zip(series['frames'], rows, strict=True):
            require(row['key'] == digest((group+'/'+ref['href']).encode())
                    and row['stamp']-series['zero'] == ref['t'], 'Exposure mismatch')
            row['t'] = ref['t']
        views.append(dict(group=group, day=series['day'], camera=series['camera'], name=series['incident'],
                          zero=series['zero'], daytime=series['daytime'], matched=status['matched_irwin'],
                          both=status['corroborated'], strict=status['strict'], issues=status['issues'],
                          seen=series['camera'] in split['seen'], trained=series['camera'] in split['trained'],
                          rows=rows))
    require(not grouped, 'Unmatched streams')
    return views


def event_times(views, flag):
    # A second camera cannot restart the clock. An alert preceding its own
    # archive reference cannot be promoted to a positive by the earlier view.
    start = min(v['zero'] for v in views)
    pre = [r for v in views for r in v['rows'] if r[flag] and r['stamp']-start < -1]
    first = min((r['stamp']-start for v in views for r in v['rows']
                 if r['t'] >= 0 and r[flag]), default=None)
    return dict(first=first, pre=len(pre))


def cohort(groups):
    out = {}
    for flag in FLAGS:
        times = [event_times(g, flag) for g in groups]
        def within(limit, clean=False):
            return sum(t['first'] is not None and t['first'] <= limit and (not clean or not t['pre'])
                       for t in times)
        out[flag] = dict(strict_minute=within(59), minute=within(60), clean_minute=within(60, True),
                         five=within(300), ten=within(600), clean_ten=within(600, True),
                         prior=sum(t['pre'] > 0 for t in times), prior_frames=sum(t['pre'] for t in times))
    return dict(n=len(groups), measures=out)


def episodes(rows, flag):
    stamps = [r['stamp'] for r in rows if r[flag]]
    return dict(frames=len(stamps), windows=int(bool(stamps)) + sum(b-a > 300 for a, b in zip(stamps, stamps[1:])))


def summary(views):
    matched, both = defaultdict(list), defaultdict(list)
    for v in views:
        if v['matched']:
            matched[v['matched']].append(v)
            if v['both']:
                both[v['matched']].append(v)
    result = dict(views=cohort([[v] for v in views]), daytime=cohort([[v] for v in views if v['daytime']]),
                  new_angle=cohort([[v] for v in views if not v['seen']]),
                  matched=cohort(list(matched.values())), both=cohort(list(both.values())))
    result['events'] = {group[0]['name']: {k: event_times(group, k) for k in FLAGS} for group in both.values()}
    result['counts'] = dict(frames=sum(len(v['rows']) for v in views),
                            pre=sum(r['t'] < -1 for v in views for r in v['rows']),
                            minute=sum(0 <= r['t'] <= 60 for v in views for r in v['rows']),
                            review=sum(r['screened'] for v in views for r in v['rows']),
                            probes=sum(r['pair'] for v in views for r in v['rows']))
    return result


def development(root):
    # The size and overlap rules were suggested by this particular archive.
    # Reconstruct available single-frame proposals only, never blind performance.
    home = root/'主模型等比直达-1218'
    original = read(home/'result.json', TUNING)
    truth = {r['key']: r['truth'] for r in read(root/'告警时刻复核/frames.json', REFERENCES)}
    scores = read(home/'scores/index.json', original['scores'])['scores']
    totals = {}
    for item, pin in zip(original['cases'], scores, strict=True):
        key = item['key']
        arms = read(home/'scores'/(key+'.json'), pin)['scores']
        raw, large = arms['normal'], arms['primary']
        row = dict(raw, good=raw['visibility'] == 'detail', follow=False, big=large['box'], aux=large['other'])
        flags = propose(row, [])
        subsets = [item['cohort']]
        if item['early'] and item['t'] < 60:
            subsets.append('early')
        for subset in subsets:
            stats = totals.setdefault(subset, dict(frames=0, proposals=0, centers=0, located=0))
            stats['frames'] += 1
            if not flags['cross']:
                continue
            stats['proposals'] += 1
            x, y, u, v = raw['box']
            labels = truth.get(key, [])
            stats['centers'] += any(a <= (x+u)/2 <= b and c <= (y+v)/2 <= d for a, c, b, d in labels)
            stats['located'] += any(_aligned(raw['box'], label, .5) for label in labels)
    return totals


def cost(rows):
    def percent(values, p):
        return sorted(values)[ceil(p * len(values))-1]
    return [[percent(v, .5), percent(v, .95)] for v in zip(*(r['ms'] for r in rows), strict=True)]


def sources(out, part, originals):
    folder = out/'encoded'/part
    ledger = read(folder/'index.json', PINS[part])
    if part == 'new':
        checked(out/'received.json', read(out/'split.json', SPLIT)['received'])
    hashes = set()
    for ref, sample in zip(originals, ledger['items'], strict=True):
        require(all(ref[k] == sample[k] for k in ('key', 'stamp', 'stream')), 'Exposure mismatch')
        meta = read(folder/ref['key']/'image.json', sample['pin'])
        require(meta['key'] == ref['key'] and meta['sha'] == ref['sha'], 'Changed source photo')
        require(meta['sha'] not in hashes, 'Duplicate source photo')
        hashes.add(meta['sha'])
    return hashes


def report(root, out, new_pin, days_pin):
    rows = verified(out, 'new', new_pin)
    controls = verified(out, 'days', days_pin)
    require(sources(out, 'new', material(out)).isdisjoint(sources(out, 'days', days(root))),
            'Overlapping source photos')
    views = join(out, rows)
    return dict(new=new_pin, days=days_pin, identity=IDENTITY, development=development(root),
                test=summary(views), background={flag: episodes(controls, flag) for flag in FLAGS},
                costs=dict(new=cost(rows), days=cost(controls)),
                script=digest(Path(__file__).read_bytes()))


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('root', type=Path)
    cli.add_argument('out', type=Path)
    cli.add_argument('new')
    cli.add_argument('days')
    args = cli.parse_args()
    print(seal(args.out/'report.json', report(args.root, args.out, args.new, args.days)))

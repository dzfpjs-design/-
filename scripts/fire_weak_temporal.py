"""Predeclared comparison of off-peak temporal support on separate acquisition dates."""
import argparse
import json
from pathlib import Path
from statistics import median

from scripts import fire_weak_eval as prior
from scripts import fire_weak_signal as weak
from scripts.fire_satellite_match import AHI, _store

# New overpasses exclude every day used in the original exercise.
UNSEEN = (
    ('2019-12-28', 'Terra', ('1250', '1300', '1310'), '1323', '1324'),
    ('2019-12-31', 'Aqua', ('1500', '1510', '1520'), '1531', '1532'),
)
PINS = {
    'HS_H08_20191228_1250_B07_FLDK_R20_S0910.DAT.bz2':
        '525905fd7c0623c9cb2bdbf15e79187c28e90ab0a8e8df89eb373536b937c4d8',
    'HS_H08_20191228_1250_B13_FLDK_R20_S0910.DAT.bz2':
        '75426a5b69404f8433cd6e73bd829fb57e7f1ca8bc24818572d6614d9e1bd3e6',
    'HS_H08_20191228_1300_B07_FLDK_R20_S0910.DAT.bz2':
        '3b600d4e34cdfdddfcbfb19e9d4d12d0cbcab081fa9f793a6149cc2223b6b323',
    'HS_H08_20191228_1300_B13_FLDK_R20_S0910.DAT.bz2':
        '92aafbfc1c787f763e83a6b31a9e6b589439decd09958f7e516a04ac01b13037',
    'HS_H08_20191228_1310_B07_FLDK_R20_S0910.DAT.bz2':
        '35bffa45e1cca91f5840b2a561edda3572fcd9b135126080e9aa6b6e97e17ca1',
    'HS_H08_20191228_1310_B13_FLDK_R20_S0910.DAT.bz2':
        '165cfdc7b937265f6a116d9d587463425dfe56f5b8a60b186b8b7b0514407f3e',
    'HS_H08_20191231_1500_B07_FLDK_R20_S0910.DAT.bz2':
        '9d79d9b3552177ed3a2d683b9bcb50a10978f9de3d7fd6c7bcd40a0b88205aad',
    'HS_H08_20191231_1500_B13_FLDK_R20_S0910.DAT.bz2':
        'f6447f64b9da6ee4eb98130efa64b07028b8f042da58a21f94249f26aa0d3e46',
    'HS_H08_20191231_1510_B07_FLDK_R20_S0910.DAT.bz2':
        'f996c43e9ba044059176e6aa8bb854c44e7a73cb2b3855d233dc6ee3472fbe9e',
    'HS_H08_20191231_1510_B13_FLDK_R20_S0910.DAT.bz2':
        'f179752bab4e99278aff1d5342fa05dfe0eaad5d6797fc9e03cb5145545cd8fa',
    'HS_H08_20191231_1520_B07_FLDK_R20_S0910.DAT.bz2':
        'fb52eae814ff7609eeb41129d1495a1cd06969d49f2f6b931f7e63026d035447',
    'HS_H08_20191231_1520_B13_FLDK_R20_S0910.DAT.bz2':
        '608cbe509986a47910849c8bb0cfa0ed7377835c6ab52d7fb66deca67b675ceb',
}


def _read(directory, spec, download=False):
    day, _, slots, _, _ = spec
    if spec not in UNSEEN:
        return prior._read(directory, day, slots, False)

    def source(slot, band):
        name = f"HS_H08_{day.replace('-', '')}_{slot}_B{band:02}_FLDK_R20_S0910.DAT.bz2"
        url = f"{AHI}/{day.replace('-', '/')}/{slot}/{name}"
        return dict(name=name, url=url, sha256=PINS[name])
    box = prior.AREA[0], prior.OCEAN[1], prior.AREA[2], prior.AREA[3]
    base, scans, _, missing = prior.replay._cell_inputs(directory, box, source, slots, download)
    if missing:
        raise FileNotFoundError(missing[0])
    return base, scans


def off_peak(grids, x, y):
    """Current cell may be on a shoulder. Require repeated local heating, not adjacency."""
    if len(grids) != 3:
        return None
    centre = grids[-1].get((x, y))
    if not weak._valid(centre):
        return None
    sw, lw = centre
    if sw < 265 or lw < 245 or sw-lw < 2:
        return None
    near = [grids[-1].get((x+i, y+j)) for i, j in weak.NEAR]
    if not all(map(weak._valid, near)):
        return None
    deltas = [s-l for s, l in near]
    if (sw-lw >= max(deltas) or sw-lw-median(deltas) < 1.5
            or sw-median(s for s, _ in near) < 1.5):
        return None
    centres = [g.get((x, y)) for g in grids]
    if not all(map(weak._valid, centres)):
        return None
    ring = [[g.get((x+i, y+j)) for g in grids] for i, j in weak.RING]
    ring = [track for track in ring if all(map(weak._valid, track))]
    if len(ring) < 56:
        return None
    supports = []
    for i, (s, l) in enumerate(centres):
        z_s, _ = weak._standardized(s, [r[i][0] for r in ring])
        z_d, _ = weak._standardized(s-l, [r[i][0]-r[i][1] for r in ring])
        supports.append(min(z_s, z_d))
    # All decisions use the point itself. A bright neighbor earns no credit.
    score = min(supports[-1], max(supports[:2]))
    if score < weak.MIN_SCORE:
        return None
    return dict(score=score, support=supports, b07=sw, b13=lw,
                higher=sum(v > sw-lw for v in deltas))


def extra(base, scans, box):
    final = list(scans.values())[-1]
    grids = [g for _, g in scans.values()]
    candidates = {}
    for y in range(box[2], box[3]+1):
        times = [s[y] for s, _ in scans.values()]
        if any(l is None or abs((s-l).total_seconds()) > 60 for s, l in times):
            continue
        if any(abs((b[0]-a[0]).total_seconds()-600) > 60 for a, b in zip(times, times[1:])):
            continue
        for x in range(box[0], box[1]+1):
            candidate = off_peak(grids, x, y)
            if candidate:
                frame = prior._frame(base, final, x, y)
                if (frame['daylight'] == 'night' and frame['anomaly'] is not True
                        and frame['quality'] in ('usable', 'suspect')):
                    candidates[x,y] = candidate
    return candidates


def queues(base, scans, box):
    active, ranked, old, eligible = prior.predict(base, scans, box)
    shoulder = extra(base, scans, box)
    original = weak.nominate(ranked, active, night=True)
    blocked = active.union(original)
    supplemental = weak.nominate(shoulder, blocked, night=True, limit=None)
    # Same number of positions as the expanded queue when extending
    # conventional peak-only review. Keep primary and old top-20 intact.
    limit = weak.CAPACITY+5
    peak = weak.nominate(ranked, active, night=True, limit=limit)
    augmented = original + supplemental[:5]
    if len(augmented) < limit:
        augmented += weak.nominate(ranked, active.union(augmented), night=True, limit=limit-len(augmented))
    policies = dict(original=original, peak25=peak, expanded=augmented, supplement=supplemental[:5],
                    all_extra=supplemental)
    return active, old, shoulder, policies, eligible


def examine(previous, clouds, fresh, output, spec, download=False):
    day, sensor, slots, first, last = spec
    directory = (output if spec in UNSEEN else fresh if spec in prior.NEW
                 else previous if day == '2019-12-30' else clouds)
    base, scans = _read(directory, spec, download)
    active, old, shoulder, policies, eligible = queues(base, scans, prior.AREA)
    sea, _, _, ocean, coverage = queues(base, scans, prior.OCEAN)
    coast = prior.cloud.sources.east_coast(clouds, False)
    for x in range(prior.OCEAN[0], prior.OCEAN[1]+1):
        for y in range(prior.OCEAN[2], prior.OCEAN[3]+1):
            lat, lon = base.coordinates(x, y)
            if lon - coast(lat) < .5:
                raise ValueError('海面对照位置有误')
    labels, raw, fixed = prior.references(previous, day, sensor, first, last,
                                         base.projection, scans[slots[-1]][0])
    single = {(x, y) for group in prior.objects.groups(prior._regions(labels)) if len(group) == 1
              for _, x, y in group}
    result = dict(day=day, eligible=eligible, reference=len(labels), primary=prior.metrics(active, labels, raw, fixed),
                  sea=dict(cells=coverage, alarms=len(sea), checks=len(ocean['expanded']),
                           all_extra=len(ocean['all_extra'])), strategies={})
    for name, queue in policies.items():
        result['strategies'][name] = dict(
            extra=prior.metrics(queue, labels, raw, fixed),
            combined=prior.metrics(active.union(queue), labels, raw, fixed),
            locations=[dict(x=x, y=y, reference=(x,y) in labels, single=(x,y) in single,
                            prior_spectral=(x,y) in old, signal=shoulder.get((x,y))) for x, y in queue])
    return result


def evaluate(previous, clouds, fresh, output, stage, *, download=False):
    prior_cases = prior.TRAIN + prior.NEW
    if set(c[0] for c in prior_cases).intersection(c[0] for c in UNSEEN):
        raise ValueError('留出日期与开发日期重叠')
    if stage not in ('development', 'independent'):
        raise ValueError('评估分组不明')
    output.mkdir(mode=0o700, parents=True, exist_ok=True)
    jobs = UNSEEN if stage == 'independent' else prior_cases
    return [examine(previous, clouds, fresh, output, row, download) for row in jobs]


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='局地双通道时间一致性补查与原方法对照')
    for k in ('previous', 'clouds', 'fresh', 'output'):
        parser.add_argument(k, type=Path)
    parser.add_argument('--stage', choices=('development', 'independent'), required=True)
    parser.add_argument('--download', action='store_true')
    args = parser.parse_args()
    result = evaluate(args.previous, args.clouds, args.fresh, args.output, args.stage, download=args.download)
    _store(args.output / f'{args.stage}.json', json.dumps(result, sort_keys=True, allow_nan=False).encode())
    for r in result:
        print(r['day'], r['strategies']['supplement']['extra'])

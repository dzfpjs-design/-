"""Out-of-site, date-purged development replay for fixed temporal smoke features."""
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from statistics import mean, median
from zoneinfo import ZoneInfo
import argparse
import io
import json
import os

from scripts.fire_onset import fingerprint, require, serialize
from scripts.fire_onset_rank import iou


INDEX = '428bd4110df9af428bc6905357ce2374b155f3daa5422b1e1f7a52e0bbfaa6ff'
SEED, EPOCHS = 185, 16
LIMIT = -0.7169448303222656
LOCAL = ZoneInfo('America/Los_Angeles')


def camera(row):
    # One archive uses FIRE-smer-... instead of FIRE_smer-....
    site = row['site']
    label = row['group'][9:].lower()
    start = label.find(site+'-')
    require(start >= 0, 'Unresolved camera')
    return label[start:]


def split(rows, site):
    held = [r for r in rows if r['site'] == site]
    days = {r['group'][:8] for r in held}
    train = [r for r in rows if r['site'] != site and r['group'][:8] not in days]
    require(train and held, 'Empty partition')
    for key in (camera, lambda r: r['digest'], lambda r: r['site'], lambda r: r['group'][:8],
                lambda r: (camera(r), r['stamp'])):
        require({key(r) for r in train}.isdisjoint(key(r) for r in held), 'Split identity overlaps')
    return train, held


def inventory(root, folder):
    import numpy as np
    from scripts import fire_feature_maps as maps, fire_feature_contrast as pool
    index = json.loads(maps.checked(folder/'contrast/train/index.json', INDEX))
    rows = maps.manifest(root, 'train', labels=True)
    by_key = {r['digest']: r for r in rows}
    require(len(by_key) == len(rows) == 2826, 'Unexpected training size')
    earlier = {}
    for g in index['groups']:
        for item in g['sequence']:
            key = item['key']
            row = by_key[key]
            stamp = row['stamp']
            today = datetime.fromtimestamp(stamp, LOCAL).strftime('%Y%m%d')
            require(today == row['group'][:8] == row['event'] and key not in earlier, 'Wrong date')
            require(all((by_key[k]['group'], by_key[k]['site']) == (row['group'], row['site'])
                        and by_key[k]['stamp'] < stamp for k in item['refs']), 'Invalid camera history')
            earlier[key] = item['refs']
    require(set(earlier) == set(by_key), 'Missing frames')
    # pool.load verifies the pinned per-group feature arrays and exact history order.
    features = {key: (v, b) for key, v, b in pool.load(root, folder, 'train')}
    require(set(features) == {k for k, refs in earlier.items() if refs} and
            all(np.isfinite(v).all() and np.isfinite(b).all() for v, b in features.values()),
            'Missing or non-finite stored inputs')
    return rows, features, earlier


def fit_fold(train, features):
    import torch
    import numpy as np
    from scripts import fire_feature_rank as fit
    selected = fit.eligible(train)
    lookup = {r['digest']: r for r in train if r['digest'] in selected}
    ids = [k for k in features if k in lookup]
    x = torch.from_numpy(np.stack([features[k][0] for k in ids])).float()
    boxes = torch.from_numpy(np.stack([features[k][1] for k in ids]))
    truth = torch.tensor([lookup[k]['box'] or [0.]*4 for k in ids], dtype=torch.float32).unsqueeze(1)
    times = torch.tensor([lookup[k]['t'] if lookup[k]['box'] else -1 for k in ids])
    match = fit.ious(boxes, truth)
    available = match.amax(1) > .2
    early = (times >= 0) & (times <= 60)
    profile = dict(fit=len(ids), controls=int((times < 0).sum()), positive=int((times >= 0).sum()),
                   used_positive=int(((times >= 0) & available).sum()), early=int(early.sum()),
                   used_early=int((early & available).sum()), keys=fingerprint(serialize(ids)))
    scale, center = torch.std_mean(x, dim=(0, 1))
    scale = scale.clamp_min(.01)
    net = fit.train_one(fit.normalize(x, center, scale), match, fit.encode(boxes, truth), times, SEED)
    return ([net], center, scale), profile


def fit_all(root, dest):
    import torch
    import cv2
    import numpy as np
    from scripts import fire_feature_maps as maps, fire_feature_contrast as pool
    from scripts import fire_feature_rank as fit, fire_feature_predict as predict
    from scripts import fire_rise_train
    torch.set_num_threads(4)
    torch.set_num_interop_threads(1)
    torch.use_deterministic_algorithms(True)
    cv2.setNumThreads(1)
    cv2.ocl.setUseOpenCL(False)
    require(fit.EPOCHS == EPOCHS and predict.LIMITS['temporal'] == LIMIT, 'Changed fixed baseline')
    rows, features, earlier = inventory(root, root/'时序特征定位')
    sites = sorted({r['site'] for r in rows})
    require(len(sites) == 14, 'Unexpected site set')
    # Training is sealed separately so evaluation-only changes cannot change the folds.
    code = [fingerprint(Path(m.__file__).read_bytes()) for m in (fit, pool, maps, predict, fire_rise_train)]
    code.append(fingerprint(Path(__file__).read_bytes().split(b'\n# EVALUATION')[0]))
    plan = maps.seal(dest/'plan.json', dict(sites=sites, seed=SEED, epochs=EPOCHS, cutoff=LIMIT,
                     index=INDEX, source=maps.FILES['train'][2], code=code, torch=str(torch.__version__),
                     numpy=np.__version__, style='temporal.spread', block_seconds=300))
    receipts = {}
    for site in sites:
        train, held = split(rows, site)
        ids = [r['digest'] for r in held]
        file = dest/'folds'/(site+'.json')
        if not file.exists():
            model, profile = fit_fold(train, features)
            raw = io.BytesIO()
            torch.save(dict(member=model[0][0].state_dict(), mean=model[1], scale=model[2]), raw)
            weights = maps.store(file.with_suffix('.pt'), raw.getvalue())
            output = {}
            keys = [k for k in ids if k in features]
            for start in range(0, len(keys), 64):
                batch = keys[start:start+64]
                vectors, boxes = zip(*(features[k] for k in batch), strict=True)
                output.update(zip(batch, predict.score_batch(vectors, boxes, model), strict=True))
            predictions = [dict(key=r['digest'], site=site, stamp=r['stamp'], group=r['group'],
                                refs=earlier[r['digest']], output=output.get(r['digest'])) for r in held]
            payload = dict(plan=plan, site=site, weights=weights, training=profile,
                           train_days=len({r['group'][:8] for r in train}),
                           excluded_days=sorted({r['group'][:8] for r in held}), rows=predictions)
            maps.seal(file, dict(payload=payload, integrity=fingerprint(serialize(payload))))
        data = file.read_bytes()
        saved = json.loads(data)
        payload = saved['payload']
        require(payload['plan'] == plan and payload['site'] == site and
                saved['integrity'] == fingerprint(serialize(payload)) and
                [r['key'] for r in payload['rows']] == ids and
                all(bool(r['output']) == bool(earlier[r['key']]) for r in payload['rows']),
                'Damaged fold checkpoint')
        maps.checked(file.with_suffix('.pt'), payload['weights'])
        receipts[site] = fingerprint(data)
        print(site, len(receipts), '/', len(sites), len(ids), payload['training']['used_early'], flush=True)
    seal = maps.seal(dest/'frozen.json', dict(plan=plan, files=receipts))
    print('sealed', seal, flush=True)
    return seal


# EVALUATION


def block_summary(rows):
    """Maximum per nonempty five-minute bin, then one equal weight per station-day."""
    buckets = defaultdict(list)
    for row in rows:
        if row['control']:
            # Pacific civil day and UNIX-aligned 5-minute bins agree at midnight.
            key = (row['site'], row['group'][:8], row['stamp']//300*300)
            buckets[key].append(row)
    blocks, days = [], defaultdict(list)
    for (site, day, stamp), items in sorted(buckets.items()):
        scored = [r for r in items if r['score'] is not None]
        highest = max(scored, key=lambda r: r['score']) if scored else None
        block = dict(site=site, date=day, start=stamp, frames=len(items), scored=len(scored),
                     key=highest['key'] if highest else None, score=highest['score'] if highest else None,
                     exceeded=bool(highest and highest['score'] >= LIMIT))
        days[site, day].append(block)
        blocks.append(block)
    daily = []
    for site, day in sorted({(r['site'], r['group'][:8]) for r in rows}):
        batch = days[site, day]
        values = [b['score'] for b in batch if b['scored']]
        hits = sum(b['exceeded'] for b in batch)
        daily.append(dict(site=site, date=day, blocks=len(batch), scored=len(values), exceeded=hits,
                          maximum=max(values, default=None), mean_peak=mean(values) if values else None,
                          rate=hits/len(values) if values else None, all_rate=hits/len(batch) if batch else None))
    scored_days = [d for d in daily if d['scored']]
    observed = [d for d in daily if d['blocks']]
    summary = dict(days=len(daily), scored_days=len(scored_days), blocks=len(blocks),
                   scored_blocks=sum(bool(b['scored']) for b in blocks),
                   exceeded=sum(b['exceeded'] for b in blocks),
                   day_mean_peak=mean(d['mean_peak'] for d in scored_days) if scored_days else None,
                   day_mean_rate=mean(d['rate'] for d in scored_days) if scored_days else None,
                   day_median_rate=median(d['rate'] for d in scored_days) if scored_days else None,
                   day_worst_rate=max(d['rate'] for d in scored_days) if scored_days else None,
                   day_any=sum(d['exceeded'] > 0 for d in daily),
                   day_mean_all=mean(d['all_rate'] for d in observed) if observed else None)
    return blocks, daily, summary


def measure(rows):
    positives = [r for r in rows if r['box']]
    first = [r for r in positives if 0 <= r['t'] <= 60]
    unresolved = [r for r in rows if r['t'] >= 0 and not r['box']]
    controls = [r for r in rows if r['control']]
    def groups(items):
        return {r['group'] for r in items}
    def on(r):
        return r['score'] is not None and r['score'] >= LIMIT
    def hits(items, level=True):
        return groups(r for r in items if (not level or on(r)) and r['iou'] >= .5)
    prior = groups(r for r in rows if r['t'] < 0 and on(r))
    early = hits(first)
    strict = hits([r for r in first if r['t'] < 60])
    days = {(r['site'], r['group'][:8]) for r in first}
    hit_days = {(r['site'], r['group'][:8]) for r in first if r['group'] in early}
    return dict(frames=len(rows), groups=len(groups(rows)), scored=sum(r['score'] is not None for r in rows),
                controls=len(controls), control_scored=sum(r['score'] is not None for r in controls),
                control_frames_above=sum(on(r) for r in controls),
                positive=len(positives), positive_groups=len(groups(positives)), hits=len(hits(positives)),
                positive_without_history=sum(r['score'] is None for r in positives),
                positive_used=sum(r['learnable'] for r in positives),
                early_frames=len(first), early_groups=len(groups(first)), early_days=len(days),
                early_hit_days=len(hit_days), early_hits=len(early), early_no_prior=len(early-prior),
                early_strict=len(strict), strict_no_prior=len(strict-prior),
                early_without_cutoff=len(hits(first, False)),
                early_above=sum(on(r) for r in first),
                early_used=sum(r['learnable'] for r in first),
                early_used_groups=len(groups(r for r in first if r['learnable'])),
                early_without_history=sum(r['score'] is None for r in first),
                unboxed=len(unresolved), unboxed_above=sum(on(r) for r in unresolved),
                early_unboxed=sum(r['t'] <= 60 for r in unresolved),
                early_unboxed_groups=len(groups(r for r in unresolved if r['t'] <= 60)-groups(first)),
                early_unboxed_above=sum(r['t'] <= 60 and on(r) for r in unresolved),
                hit_groups=sorted(early))


def evaluate(root, dest, seal):
    import torch
    from scripts import fire_feature_rank as fit, fire_feature_maps as maps
    frozen = json.loads(maps.checked(dest/'frozen.json', seal))
    rows, features, earlier = inventory(root, root/'时序特征定位')
    lookup = {r['digest']: r for r in rows}
    eligible = fit.eligible(rows)
    results, summaries = [], {}
    for site, pin in frozen['files'].items():
        payload = json.loads(maps.checked(dest/'folds'/(site+'.json'), pin))['payload']
        records = []
        for item in payload['rows']:
            key = item['key']
            actual = lookup.pop(key)
            require(all(item[k] == actual[k] for k in ('stamp', 'group', 'site')) and
                    site == item['site'] and earlier[key] == item['refs'], 'Misaligned held-out data')
            output, box = item['output'], actual.get('box')
            potential = None
            if output and box:
                overlaps = fit.ious(torch.from_numpy(features[key][1]), torch.tensor(box, dtype=torch.float32))
                potential = float(overlaps.max())
            records.append(dict(key=key, site=site, group=actual['group'], stamp=actual['stamp'],
                                t=actual['t'], box=box, score=output['score'] if output else None,
                                control=key in eligible and not box, proposal_iou=potential,
                                learnable=potential is not None and potential > .20,
                                iou=iou(output['spread'], box) if output and box else 0.))
        results.extend(records)
        summaries[site] = dict(metrics=measure(records), background=block_summary(records)[2],
                               train_days=payload['train_days'], sample=payload['training'])
    require(not lookup, 'Fold coverage incomplete')
    blocks, days, background = block_summary(results)
    artifacts = {name: maps.seal(dest/(name+'.json'), records) for name, records in
                 [('assessment', results), ('blocks', blocks), ('days', days)]}
    report = dict(frozen=seal, cutoff=LIMIT, artifacts=artifacts, sites=summaries,
                  metrics=measure(results), background=background,
                  evaluation=fingerprint(Path(__file__).read_bytes()))
    print('summary', maps.seal(dest/'summary.json', report))


if __name__ == '__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    args = parser.parse_args()
    source = args.root.resolve()
    destination = source/'季节值守/站点交叉验证'
    evaluate(source, destination, fit_all(source, destination))


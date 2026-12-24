"""Causal archive replay for localization. Never changes the operating alarm threshold."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

from generic_agents import fire_area_match as runtime
from generic_agents.smoke_regions import distinct, local
from scripts import fire_area_match_score as area, fire_continuity_controls as clips
from scripts import fire_continuity_model as model, fire_position_comparison as pc
from scripts import fire_position_audit as audit, fire_track_score as track
from scripts.fire_feature_maps import checked, digest, seal
from scripts.fire_onset import require
from scripts.fire_onset_rank import iou


def single(box):
    return [dict(score=1., box=box)] if box else []


def supplement(base, box):
    """Preserve every displayed original. Only a separate new location can be added."""
    if box and local(box) and all(distinct(row['box'], box) for row in base):
        return [*base, dict(score=0., box=box)]
    return base


def assignments(frames, regions):
    truth = {key: row['boxes'] for key, row in frames.items()}
    training = model.training_rows(frames, regions, truth)
    models, splits = {}, {}
    for holdout, train in model.partitions(frames):
        allowed = set(train)
        weights = model.fit([row for row in training if row[0] in allowed])
        for key in holdout:
            require(key not in models, 'Duplicate held-out photo')
            models[key] = weights
        splits[frames[holdout[0]]['group']] = dict(held=holdout, train=train, model=weights)
    require(models.keys() == frames.keys(), 'Lost held-out photo')
    return models, dict(folds=splits, external=model.fit(training))


def stream(rows, weights, regions=None):
    """Run in camera order. No next image, label, track ID or matching result as input."""
    last = None
    for meta, views, photo in rows:
        key = meta['id']
        stable, history, previous, recent = False, None, None, None
        if last:
            old, image, candidate, box, old_temporal = last
            stable = pc.rule.stable(old, meta, image, photo)
            if stable:
                history = candidate
                if runtime.compatible(image, photo):
                    previous = box
                    recent = old_temporal
        proposal, baseline = pc.rule.choices(views[1:], prior=history)
        options = regions[key] if regions is not None else model.candidates(views)
        selected = model.choose(options, weights[key] if regions is not None else weights, previous)
        temporal = baseline['temporal']
        # Keep the existing crop box unchanged. Neither veto may create a position.
        selected['agreement'] = temporal if iou(temporal, selected['ranked']) >= .5 else None
        selected['repeated'] = temporal if iou(temporal, recent) >= .5 else None
        last = meta, photo, proposal, selected['refined'], temporal
        yield dict(meta=meta, choices=dict(temporal=baseline['temporal'], **selected),
                   alerted=views[0][0][0] >= .5, stable=stable)


def comparisons(frame_rows, originals):
    methods = defaultdict(dict)
    for row in frame_rows:
        key = row['meta']['id']
        require(key not in methods['primary'] and row['alerted'] == bool(originals[key]),
                'Baseline alarm changed')
        base = methods['primary'][key] = originals[key]
        for name, box in row['choices'].items():
            methods[name][key] = single(box)
            methods['primary+'+name][key] = supplement(base, box)
    require(originals.keys() == methods['primary'].keys(), 'Different photo set')
    return methods


def score_archive(frames, photos, relations, methods):
    groups = defaultdict(list)
    for row in relations:
        groups[row['a']['digest'], row['b']['digest']].append(row)
    ok = {(a,b): rows[0]['dt'] <= track.MAX_GAP and runtime.compatible(photos[a], photos[b])
          for (a,b), rows in groups.items()}
    results = {}
    reference = {}
    for name, predictions in methods.items():
        selected, matched = area._selections(frames, predictions, 'primary')
        images, pairs = Counter(), Counter()
        identified = {}
        for k, item in frames.items():
            targets, found = len(item['boxes']), len(matched[k])
            images.update(shown=int(bool(selected[k])), boxes=len(selected[k]), hit=found,
                          unmatched=len(selected[k])-found, labelled=targets,
                          multi_hit=found if targets>1 else 0, multi_all=int(targets>1 and found==targets))
        for pair, rows in groups.items():
            counts = area._transition(rows, selected, matched, ok[pair], True)
            pairs.update(counts)
            for rel in rows:
                if not rel['same_plume'] or rel['dt']>track.MAX_GAP:
                    continue
                a, b = pair
                i, j = rel['a']['index'], rel['b']['index']
                count = int(i in matched[a].values()) + int(j in matched[b].values())
                pairs['located_'+str(count)] += 1
                identified[a, i, b, j] = count
        if name == 'primary':
            reference = identified
        require(reference.keys() == identified.keys() and pairs['same'] == len(identified)
                and pairs['located_2'] == pairs['same_located'], 'Mismatched transition set')
        pairs.update(both_from_neither=sum(reference[k]==0 and n==2 for k,n in identified.items()),
                     both_from_one=sum(reference[k]==1 and n==2 for k,n in identified.items()),
                     lost_both=sum(reference[k]==2 and n<2 for k,n in identified.items()))
        results[name] = dict(images=images, pairs=pairs)
    return results


def workload(rows):
    """Count views, not alarm incidents or camera-days. No assumption of independence."""
    results = defaultdict(Counter)
    for row in rows:
        for name, box in row['choices'].items():
            results[name].update(frames=1, base=int(row['alerted']), shown=int(bool(box)),
                                 extra=int(bool(box) and not row['alerted']))
    return results


def score_masks(root, predictions):
    counts = defaultdict(Counter)
    for row in audit.masks(root, 'vn', [dict(p, baseline=None) for p in predictions]):
        for name, box in row['choices'].items():
            if row['status'] != 'valid':
                counts[name].update(unscored=1)
            else:
                counts[name].update(images=1, proposed=int(bool(box)),
                                    center=int(bool(row['matched'][name])))
    return counts


def long_controls(root, output, fit, pin, *, extra=False):
    """Report earlier four-frame probes separately. Never add their counts to full clips."""
    name = 'ordinal' if extra else 'timeline'
    source = clips.ordered(root, output/name, pin, extra=extra)
    probes = {m['id']: views for m, views, _ in pc.ordered(root, 'stress', pc.REFERENCE['stress'])}
    def validated():
        for meta, views, photo in source:
            require(('stamp' in meta) != extra, 'Unexpected time basis')
            if meta['id'] in probes:
                previous = probes[meta['id']]
                for a, b in zip(views, previous, strict=True):
                    for (s, box), (t, other) in zip(a,b,strict=True):
                        require(abs(s-t) < 1.e-4 and (box == other or (box and other and
                                max(abs(x-y) for x,y in zip(box,other,strict=True)) < 1.e-4)),
                                'Shared probes differ')
            yield meta, views, photo
    rows = list(stream(validated(), fit))
    groups = defaultdict(list)
    for row in rows:
        groups[row['meta']['group']].append(row)
    untouched = [row for row in rows if row['meta']['id'] not in probes]
    expected = 18 if extra else 2
    require(len(groups) == expected and all([x['meta']['frame'] for x in v] == list(range(180))
            and not v[0]['stable'] for v in groups.values()), 'Missing or unordered video')
    require(len(untouched)==176*expected, 'Unexpected number of shared probes')
    exposures = seal(output/'eval'/(name+'-predictions.json'), dict(input=pin, predictions=rows))
    return dict(results=exposures, shared_with_stress=expected*4, total=workload(rows),
                excluding_stress=workload(untouched),
                per_clip={name:workload(group) for name,group in groups.items()})


def additional(root, output, index, main):
    """Apply the exact pre-existing model to the remaining ordinal clips without refitting."""
    folder = output/'eval'
    metrics = json.loads(checked(folder/'archive.json', main))
    frozen = json.loads(checked(folder/'locations.json', metrics['locations']))
    require(frozen['code'] == code_pins(), 'Scoring procedure changed')
    fit = json.loads(checked(folder/'folds.json', frozen['fit']))['external']
    results = long_controls(root, output, fit, index, extra=True)
    require(not results['per_clip'].keys() & metrics['timeline']['per_clip'].keys(), 'Repeated video')
    return seal(folder/'ordinal.json', dict(reference=main, inputs=index, ordinal=results))


def code_pins():
    code = {m.__name__:digest(Path(m.__file__).read_bytes()) for m in
            (model, pc, pc.rule, area, runtime, track, clips, audit)}
    code['procedure'] = digest(Path(__file__).read_bytes())
    return code


def benchmark(root, output, pin):
    folder = output/'eval'
    frames, photos, primary, relations = area.load(root)
    rows = {k: list(pc.ordered(root, k, pc.REFERENCE[k])) for k in ('archive','vn','stress')}
    regions = {}
    for meta, views, jpeg in rows['archive']:
        key = meta['id']
        require(key not in regions and jpeg == photos[key] and meta['stamp'] == frames[key]['stamp']
                and meta['camera'] == frames[key]['site'] and meta['group'] == frames[key]['group'],
                'Misaligned photo')
        regions[key] = model.candidates(views)
    require(regions.keys() == frames.keys(), 'Incomplete archive')
    weights, fitted = assignments(frames, regions)
    fit_pin = seal(folder/'folds.json', fitted)
    predictions = {k: list(stream(group, weights, regions) if k=='archive'
                           else stream(group, fitted['external'])) for k, group in rows.items()}
    locations = seal(folder/'locations.json', dict(code=code_pins(), fit=fit_pin,
                                                  sources=pc.REFERENCE, predictions=predictions))
    scores = score_archive(frames, photos, relations, comparisons(predictions['archive'], primary))
    require(sum(map(len, predictions.values())) == 614 and len(predictions['stress']) == 80
            and len(predictions['vn']) == 72, 'Wrong control or mask cohort')
    controls = long_controls(root, output, fitted['external'], pin)
    return seal(folder/'archive.json', dict(locations=locations, scores=scores, timeline=controls,
                                           stress=workload(predictions['stress']),
                                           masks=score_masks(root, predictions['vn'])))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('root', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--index', default=clips.ORIGINAL)
    parser.add_argument('--additional', metavar='ARCHIVE_SHA256')
    args = parser.parse_args()
    if args.additional:
        print(additional(args.root, args.output, args.index, args.additional))
    else:
        print(benchmark(args.root, args.output, args.index))

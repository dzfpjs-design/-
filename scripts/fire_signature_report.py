"""Compare frozen additions with the two original detectors and prior boundary learner."""
import argparse
import os
from pathlib import Path

from scripts import fire_signature_predict as scoring, fire_outline_report as baseline
from scripts.fire_onset import require, read, serialize, fingerprint
from scripts.fire_outline_peaks import clips, sha, seal

ref, trial = baseline.ref, scoring.trial
PREVIOUS = '6539cc9c432669e016db09e2827a03494753fb11cfd326617eff8de7dccf797a'
PRIOR_WEIGHTS = 'cbee98a58336809ff9b530fe01fe31457ad80ebcc8e7b297105df03b8be36760'
METHODS = ('base', 'joint', 'contour', *trial.ARMS)


def replay_plan(folder, expected, settings):
    stamps = {k: sha(folder/f'{k}.json') for k in scoring.PARTS}
    require(fingerprint(serialize(stamps)) == expected, 'Changed predictions')
    plan = read(folder/'plan.json')
    require(plan == settings, 'Changed configuration')
    return stamps, sha(folder/'plan.json')


def audit(root, pin, selected):
    home = root/trial.HOME
    motion = root/clips.HOME/'replay'
    settings = scoring.freeze(root, selected)
    original = baseline.scoring.freeze(root, PRIOR_WEIGHTS)
    latest = home/'replay'
    prior = root/baseline.HOME/'replay'
    stamps, plan = replay_plan(latest, pin, settings)
    former, source = replay_plan(prior, PREVIOUS, original)
    base = read(motion/'plan.json')
    inputs, key = replay_plan(motion, trial.old.tiles.REPLAY, ref.replay.recipe(root, base['device']))
    fit = motion.parent/'fit'
    choice = read(fit/'selected.json', ref.replay.SELECTED)
    known = set(read(fit/'plan.json', choice['plan'])['split']['seen_sites'])
    reference = read(root/'时序特征定位/audit.json', ref.photos.AUDIT)['rows']
    previous = read(root/'季节值守/对照汇总.json', ref.dense.PROOF)
    separate = read(motion.parent/'reference/predictions.json', ref.REFERENCE)
    archive, days, seen = [], {}, set()
    for part in scoring.PARTS:
        frames, entries = clips.read(root, part)
        batch = read(motion/f'{part}.json', inputs[part])
        require(batch['plan'] == key, 'Conflicting source')
        ref.replay.check(entries, batch['rows'])
        now = read(latest/f'{part}.json', stamps[part])
        old = read(prior/f'{part}.json', former[part])
        require(now['plan'] == plan and old['plan'] == source and now['part'] == old['part'] == part,
                'Changed test split')
        scoring.validate(trial.old.tiles.load(root, part), now['rows'])
        if part in clips.maps.SOURCES:
            labels = [r for r in reference if r['part'] == part]
        elif part == 'reserved':
            labels = separate['rows']
        else:
            rel = '固定机位/双模型/'+part+'.json'
            labels = read(root/'季节值守'/rel, previous['sources'][rel])['rows']
        rows = []
        for f, m, y, former_row, predictor in zip(frames, batch['rows'], labels, old['rows'],
                                                  now['rows'], strict=True):
            row = ref.align(f, m, y, base['cutoff'])
            baseline.attach(row, former_row, original['cutoffs'])
            require(row['key'] == predictor['key'] and row['state'] == predictor['state']
                    and row['key'] not in seen, 'Mixed or repeated exposure')
            seen.add(row['key'])
            row['scores'].update(predictor['scores'])
            for method in trial.ARMS:
                candidate = predictor['scores'].get(method)
                row['signals'][method] = baseline.decision(row['base'], candidate, settings['cutoffs'][method])
            rows.append(row)
        if part in clips.maps.SOURCES:
            archive.extend(r for r in rows if r['kind'] != 'continuous')
        if part not in clips.maps.SOURCES or part in ('clear', 'watch'):
            days[part] = dict(total=len(rows), **{k: ref.day(rows, k) for k in METHODS})
    new = [r for r in archive if r['group'].rsplit('_', 1)[1].split('-')[0] not in known]
    silent = {s['group'] for s in read(root/'高敏烟雾/first-minute.json', ref.SILENT)['groups']
              if s['state'] == 'silent'}
    output = dict(code=sha(Path(__file__)), selected=selected, predictions=pin, previous=PREVIOUS,
                  all={k: ref.archived(archive, k, silent) for k in METHODS},
                  other_site={k: ref.archived(new, k, silent) for k in METHODS},
                  geometry={k: ref.diagnostic(archive, k) for k in ('ordered', 'contour', *trial.ARMS)},
                  controls=days)
    require(len(seen) == 12685 and sum(v['total'] for v in days.values()) == 10798
            and output['all']['base']['early_views'] == 28, 'Wrong replay population')
    return output


if __name__ == '__main__':
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('root', type=Path)
    cli.add_argument('pin')
    cli.add_argument('selected')
    args = cli.parse_args()
    root = args.root.resolve()
    report = audit(root, args.pin, args.selected)
    for k, r in report['all'].items():
        print(k, r['early_hits'], r['strict_no_prior'], r['hits'], r['prior'],
              report['other_site'][k]['early_hits'],
              sum(day[k]['extra_episodes'] for day in report['controls'].values()))
    print('summary', seal(root/trial.HOME/'summary.json', report))

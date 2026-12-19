"""Post-hoc diagnostic on already opened views. Remove just the box area cap."""
import argparse
from collections import defaultdict, Counter
from io import BytesIO
from itertools import combinations
from pathlib import Path

from PIL import Image
import numpy as np

from generic_agents.smoke_sequence import _aligned
from scripts import fire_thai_audit as audit, fire_thai_replay as run, fire_aus_overlap as spatial
from scripts.fire_extra_rule import small, MIN_IOU
from scripts.fire_feature_maps import digest, seal
from scripts.fire_fresh_source import require

CONTROL = '546057db86d29d229990e5cb3f9138822aa1ec3893707cc9fab7e1daba17f8b5'
REFERENCE = (run.audit.SCORES, audit.SCORES, CONTROL)


def compare(corners):
    original = spatial.hints(corners)['same']
    eligible = [(i, j, p, box) for i, tile in enumerate(corners)
                for j, (p, box) in enumerate(tile) if p >= .05 and box]
    all_pairs, kept = [], []
    for (i, a, p, x), (j, b, q, y) in combinations(eligible, 2):
        if i != j or a == b or max(p, q) < .2 or not _aligned(x, y, MIN_IOU):
            continue
        if not spatial.within(i, (x[0]+x[2]+y[0]+y[2])/4, (x[1]+x[3]+y[1]+y[3])/4):
            continue
        item = (p*q, x if p >= q else y)
        all_pairs.append(item)
        if small(x) and small(y):
            kept.append(item)

    def best(pairs):
        return max(pairs, key=lambda pair: pair[0])[1] if pairs else None

    require(best(kept) == original, 'Diagnostic differs from the original rule')
    return original, best(all_pairs)


def examples(root, pins):
    read = spatial.read
    au = root/run.trial.aus.HOME
    for dataset, folder, pin, source in (
        (run.trial.aus, au/'replay', pins[0], run.trial.SOURCE),
        (run.th, root/run.HOME, pins[1], run.SOURCE),
    ):
        ledger = read(folder/'scores.json', pin)
        files = dict(ledger['files'])
        for (row, _), (identity, raw) in zip(dataset.images(root, source), dataset.masks(root, source),
                                             strict=True):
            key = row['sha256']
            item = read(folder/key/'scores.json', files.pop(key))
            require(row['id'] == identity and item['sha'] == key and item['input'] == ledger['input'],
                    'Mismatched records')
            if dataset is run.th:
                mask, status = audit.annotation(raw, (row['width'], row['height']))
                require(status == 'valid', 'Missing reference')
                group = 'thai'
            else:
                with Image.open(BytesIO(raw)) as im:
                    mask = np.asarray(im) == 255
                group = row['cohort']
            yield group, row['group'], item['views'][1:], mask
        require(not files, 'Unexpected views')
    if len(pins) == 2:
        return
    folder = au/'controls'
    background = read(folder/'index.json', pins[2])
    files = dict(background['files'])
    for clip in read(folder/'views.json', background['input'])['groups']:
        for row in clip['items']:
            key = row['key']
            item = read(folder/key/'scores.json', files.pop(key))
            require(item['key'] == key and item['input'] == background['input'], 'Changed control')
            yield clip['kind'], clip['video'], item['views'], None
    require(not files, 'Unexpected control')


def evaluate(root, pins=REFERENCE):
    require(len(pins) in (2, 3), 'Expected Australian and Thai scores plus optional controls')
    totals = defaultdict(Counter)
    touched = defaultdict(set)
    for group, scene, corners, mask in examples(root, pins):
        old, new = compare(corners)
        count = totals[group]
        count['views'] += 1
        count['added'] += int(old is None and new is not None)
        for mode, box in [('original', old), ('uncapped', new)]:
            count[mode] += int(box is not None)
            if box is not None:
                touched[group, mode].add(scene)
            if mask is not None:
                count[mode+'_center'] += int(run.audit.compare(mask, box)['centered'])
    expected = dict(main=36, supplement=34, thai=56)
    if len(pins) == 3:
        expected.update(control=60, fog=60)
    require({k: v['views'] for k, v in totals.items()} == expected, 'Changed split')
    for k, v in totals.items():
        for mode in ('original', 'uncapped'):
            v[mode+'_groups'] = len(touched[k, mode])
    return dict(script=digest(Path(__file__).read_bytes()), counts=totals, sources=list(pins))


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('root', type=Path)
    cli.add_argument('--scores', nargs=2, metavar=('AU', 'TH'))
    cli.add_argument('--controls', help='Stress replay checksum, requires --scores')
    args = cli.parse_args()
    if args.controls and not args.scores:
        cli.error('--controls requires --scores')
    pins = tuple(args.scores) if args.scores else REFERENCE
    if args.controls:
        pins += (args.controls,)
    if pins != REFERENCE:
        # Re-validate the independent decisions before using reruns in the diagnostic.
        run.audit.evaluate(args.root, pins[0])
        audit.evaluate(args.root, pins[1])
    report = evaluate(args.root, pins)
    dest = 'area-comparison.json' if len(pins) == 3 else 'area-without-controls.json'
    print('diagnostic', seal(args.root/run.HOME/dest, report))
    if len(pins) == 2:
        print('No interference controls evaluated')
    for name, result in report['counts'].items():
        print(name, dict(result))

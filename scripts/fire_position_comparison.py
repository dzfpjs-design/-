"""Seal image-space review proposals before opening any segmentation or track labels."""
import argparse
import json
from pathlib import Path

from scripts import fire_position_background as bg, fire_position_rule as rule
from scripts import fire_aus_audit as au, fire_thai_audit as thai
from scripts.fire_feature_maps import checked, digest, seal
from scripts.fire_fresh_source import require
from scripts.fire_smoke_area_check import CONTROL

batch = bg.batch
RULE = '7e747a5ec0fff3835fe2ff7f241c72a6f2d9431b19554fcaa7441bbde321665b'
VN_SOURCE = 'e29cdbbb4da6d4cb121c22bc855d242dc82d74c493fbd83f3c7a335aa8c2f156'
REFERENCE = dict(archive='d51054a375bf933e7ce0afece27e8950e28e98242d6b2461aa7f14a07d7f80d5', vn='20f47bdbb34449534571dd8f751f3de3e304d2c9bf64bcd912295131880f3fe7', stress='cd3999aacd891e77f1b3a79179b5fa989c6ef063658ed50c54ac2145f4f8bb9f')
KNOWN = dict(au=au.SCORES, th=thai.SCORES, controls=CONTROL)


def read(path, pin):
    return json.loads(checked(path, pin))


def ordered(root, part, pin):
    folder = root/batch.HOME/part
    index = read(folder/'scores.json', pin)
    files = dict(index['files'])
    if part == 'stress':
        for group in bg.read(folder, index['inputs']):
            for row in group['rows']:
                key = row['id']
                result = read(folder/key/'results.json', files.pop(key))
                require(result['key'] == key and result['inputs'] == index['inputs'], 'Foreign control')
                meta = dict(id=key, group=group['group'], camera=group['group'], frame=row['frame'],
                            kind=group['kind'], window=1)
                yield meta, result['views'], checked(folder/key/'full.jpg', key)
    else:
        for ref in batch.inputs(root, part, index['input']):
            row = ref['row']
            key = row['sha256']
            result = read(folder/key/'scores.json', files.pop(key))
            batch.run.validate_output(result, index['input'], key)
            yield row, result['views'], checked(folder/key/'0.jpg', ref['images'][0])
    require(not files, 'Unexpected predictions')


def known(root, part):
    parent = root/au.aus.HOME
    if part == 'controls':
        folder = parent/'controls'
        index = read(folder/'index.json', CONTROL)
        files = dict(index['files'])
        for group in read(folder/'views.json', index['input'])['groups']:
            for row in group['items']:
                key = row['key']
                result = read(folder/key/'scores.json', files.pop(key))
                require(result['input'] == index['input'] and result['key'] == key, 'Invalid control')
                yield dict(id=key, kind=group['kind'], group=group['video']), [None, *result['views']], None
    else:
        module, folder, source = ((au.aus, parent/'replay', au.trial.SOURCE) if part == 'au'
                                  else (thai.run.th, root/thai.run.HOME, thai.run.SOURCE))
        index = read(folder/'scores.json', KNOWN[part])
        files = dict(index['files'])
        for row, _ in module.images(root, source):
            key = row['sha256']
            entry = read(folder/key/'scores.json', files.pop(key))
            require(entry['input'] == index['input'] and entry['sha'] == key, 'Invalid group')
            yield row, entry['views'], None
    require(not files, 'Unexpected exposure')


def decisions(stream):
    previous, image, prior = None, None, None
    for row, views, jpeg in stream:
        full, *crops = views
        same = bool(jpeg and previous and rule.stable(previous, row, image, jpeg))
        prior, choices = rule.choices(crops, prior=prior if same else None)
        previous, image = row, jpeg
        baseline = None if full is None else (full[0][1] if full[0][0] >= .5 else None)
        yield dict(meta=row, comparable=same, choices=choices, baseline=baseline,
                   alerted=None if full is None else full[0][0] >= .5)


def protocol(pins):
    require(digest(Path(rule.__file__).read_bytes()) == RULE, 'Proposal rule changed')
    return dict(procedure=digest(Path(__file__).read_bytes()), rule=RULE, known=KNOWN, new=pins,
                comparison='small vs unrestricted vs extra support vs adjacent view',
                timing='archival seconds only, no seconds inferred from ordinal numbers')


def propose(root, pins):
    import cv2
    cv2.setNumThreads(1)
    out = root/batch.HOME
    spec = seal(out/'comparison.json', protocol(pins))
    groups = {}
    for key, count in dict(au=70, th=56, controls=120, archive=462, vn=72, stress=80).items():
        stream = known(root, key) if key in KNOWN else ordered(root, key, pins[key])
        rows = list(decisions(stream))
        require(len(rows) == len({r['meta']['id'] for r in rows}) == count, 'Changed cohort')
        groups[key] = rows
    return seal(out/'positions.json', dict(protocol=spec, groups=groups))


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('root', type=Path)
    for key, pin in REFERENCE.items():
        cli.add_argument('--'+key, default=pin)
    args = cli.parse_args()
    print('proposals', propose(args.root, {k: getattr(args, k) for k in REFERENCE}))

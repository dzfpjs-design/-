"""Compare actual top-box matches, control burden and first-minute history for the same rules."""
import os
from pathlib import Path
import sys

from scripts import fire_public_controls as controls, fire_public_minute as minute
from scripts.fire_onset import read, require, fingerprint, serialize
from scripts.fire_pyro25_archive import seal
from scripts import fire_pyro25_predict as sweep
from scripts import fire_public_score as paired

EXTRA = 'cross_checked'
UNCERTAIN = 'baldmtcafirecameraconfirmsfiretotheswat1133am'
# Visually checked only after scoring. The boxes target a night light, not verified smoke.
NIGHT = 'hpwren_figlib_tpwmobocx01000/2021-01-15'


def restore(root, dest, lock, history, *, verify_images=True):
    if history:
        items = minute.inputs(root)
        plan = minute.plan(items)
        base = root
    else:
        items = controls.inputs(root)
        plan = {**sweep.protocol(), 'images':controls.PIN,
                'implementation':fingerprint(Path(controls.__file__).read_bytes())}
        base = root/'外部干扰'
    key = fingerprint(serialize(plan))
    read(dest/'control-plan.json', key)
    index = read(dest/'controls.json', lock)
    blocks = index['blocks']
    require(index['plan'] == key and set(blocks) == {f'{i:04d}.json' for i in range(0, len(items), 8)},
            'Changed block list')
    rows = []
    for i in range(0, len(items), 8):
        path = dest/'results'/f'{i:04d}.json'
        pin = blocks[path.name]
        require(path.exists() and read(path.with_suffix('.receipt')) == pin, 'Changed control block')
        # Review reuses a pinned report and verifies the rendered frames individually.
        if verify_images:
            require(controls.job((base, path, key, items[i:i+8])) == pin, 'Changed inputs')
        block = read(path, pin)
        require(block['plan'] == key and [(r['file'],r['sha256'],r['group']) for r in
                block['rows']] == items[i:i+8], 'Unmatched source identifiers')
        rows.extend(block['rows'])
    require(len(rows) == len(items) == len({v['sha256'] for v in rows}), 'Missing frames')
    return {v['sha256']: v for v in rows}


def location(row, key):
    score, box = decision(row['wire']['scores'], key)
    return box if score >= sweep.THRESHOLD else None


def decision(scores, key):
    if key == EXTRA:
        # The full Raccoon pass is not independent support for its own crop.
        return sweep.agree(scores['primary'], scores['windows'],
                           [scores[k] for k in ('secondary', 'sensitive')])
    return scores[key]


def audit(rows):
    """Post-hoc sensitivity analysis. Keep all first-pass predictions and labels immutable."""
    methods = {}
    positives = [v for v in rows if v['labels']]
    for key in (*sweep.MODELS, EXTRA):
        correct, wrong = [], []
        for row in positives:
            result = paired.match(decision(row['wire']['scores'], key), row['labels'])
            if isinstance(result, int):
                correct.append(row)
            elif result == 'off_target':
                wrong.append(row)
        methods[key] = dict(hits=len(correct), groups=len({r['group'] for r in correct}),
                            off=len(wrong), new_off=sum(not location(r, 'primary') for r in wrong),
                            new_groups=sorted({r['group'] for r in correct} -
                                              {r['group'] for r in positives
                                               if isinstance(r['outcomes']['wire']['primary'], int)}))
    return dict(positive=len(positives), groups=len({r['group'] for r in positives}), methods=methods)


def measure(negative, archive, rows):
    from scripts.fire_plume_metrics import _events
    methods = {}
    for key in (*sweep.MODELS, EXTRA):
        false = [r for r in negative.values() if location(r, key)]
        added = [r for r in false if not location(r, 'primary')]
        test = _events(rows, set(), lambda r: location(archive[r['key']], key))
        methods[key] = dict(negative=len(false), negative_groups=len({r['group'] for r in false}),
                            extra_negative=len(added), **{k: test[k] for k in
                            ('hit_frames', 'marked_hints', 'early_hits', 'strict', 'center_hits',
                             'prior', 'prior_groups', 'unmarked_hints', 'early_seconds', 'strict_groups')})
    marked = [v for v in rows if v['truth']]
    return dict(controls=len(negative), control_groups=len({v['group'] for v in negative.values()}),
                marked=len(marked), eligible=len({v['group'] for v in marked}),
                pre=sum(v['kind'] == 'pre_onset' for v in rows),
                unknown=sum(v['kind'] in ('omitted', 'missing_annotation') for v in rows),
                methods=methods)


def run(root, locks, score):
    home = root/'早期观测增补'
    negative = restore(root, home/'干扰', locks[0], False)
    archive = restore(root, home/'首分钟', locks[1], True)
    require(not negative.keys() & archive.keys(), 'Overlapping controls')
    result = measure(negative, archive, minute.prefix(root))
    rows = [r for r in read(home/'paired-score.json', score)['rows'] if not r['flags']]
    nemo = [r for r in rows if r['provider'] == 'nemo']
    pyro = [r for r in rows if r['provider'] != 'nemo']
    retained = [r for r in nemo if r['group'] != UNCERTAIN]
    require(len(nemo)-len(retained) == 2, 'Unexpected alias count')
    print(seal(home/'replay.json', dict(locks=locks, score=score, **result,
               pyro=audit(pyro), nemo=audit(nemo), conservative=audit(retained))))


if __name__ == '__main__':
    os.umask(0o077)
    require(len(sys.argv) == 5, 'Expected root, controls, minute and score digests')
    run(Path(sys.argv[1]).resolve(), sys.argv[2:4], sys.argv[4])

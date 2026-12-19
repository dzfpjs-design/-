"""Score a sealed two-view comparison. Report scenes, not independent fires or time."""
from collections import Counter, defaultdict
from io import BytesIO
import json
from pathlib import Path
from statistics import median
import sys

import numpy as np
from PIL import Image

from scripts import fire_thai_replay as run
from scripts.fire_feature_maps import checked, digest, seal
from scripts.fire_fresh_source import require

SCORES = 'b554b6bbc1c399b0c6b1306227945400f558fc33f7be3938f6d94f169bf7b4fc'


def annotation(raw, size):
    if raw is None:
        return None, 'unknown'
    with Image.open(BytesIO(raw)) as image:
        require(image.format == 'PNG' and image.mode in ('RGB', 'L') and image.size == size,
                'Unexpected annotation geometry or format')
        if image.mode == 'RGB':
            r, g, b = image.split()
            require(r.tobytes() == g.tobytes() == b.tobytes(), 'Unexpected color mask')
            image = r
        levels = image.histogram()
        # All 56 reference masks have two well-separated bands, [0,8] and [247,255].
        require(not sum(levels[9:247]), 'Ambiguous mask values')
        if not sum(levels[247:]):
            return None, 'empty'
        require(sum(levels[:9]) > 0, 'No background in annotation')
        return np.asarray(image) >= 128, 'valid'


def records(root, pin):
    out = root/run.HOME
    scores = json.loads(checked(out/'scores.json', pin))
    files = dict(scores['files'])
    predictions = []
    for ref in run.inputs(root, out, scores['input']):
        row = ref['row']
        key = row['sha256']
        folder = out/key
        require(len(ref['images']) == 5, 'Missing view')
        for i, checksum in enumerate(ref['images']):
            checked(folder/f'{i}.jpg', checksum)
        result = json.loads(checked(folder/'scores.json', files.pop(key)))
        run.validate_output(result, scores['input'], key)
        predictions.append((row, result))
    require(not files, 'Extra scores')
    # Only a complete set of unchanged decisions may proceed to the first mask.
    masks = run.th.masks(root, run.SOURCE)
    for (row, result), (key, raw) in zip(predictions, masks, strict=True):
        require(key == row['id'], 'Mismatched mask')
        size = row['width'], row['height']
        mask, status = annotation(raw, size)
        methods = {}
        if mask is not None:
            methods = {k: run.audit.compare(mask, v) for k, v in result['choices'].items()}
        yield dict(row=row, status=status, foreground=int(mask.sum()) if mask is not None else None,
                   methods=methods, ms=result['ms'])


def describe(samples):
    valid = [v for v in samples if v['status'] == 'valid']
    groups = defaultdict(list)
    for v in valid:
        groups[v['row']['group']].append(v)
    paired = [g for g in groups.values() if len(g) == 2]
    result = {}
    for k in valid[0]['methods'] if valid else ():
        counts = {field: sum(v['methods'][k][field] for v in valid)
                  for field in ('proposed', 'contact', 'centered')}
        hits = [sum(v['methods'][k]['centered'] for v in g) for g in paired]
        result[k] = dict(**counts, at_least_one=sum(n > 0 for n in hits), both=hits.count(2))
    return dict(labels=dict(Counter(v['status'] for v in samples)), pairs=len(paired), methods=result)


def evaluate(root, pin):
    samples = list(records(root, pin))
    run.validate([v['row'] for v in samples])
    areas = {a: describe([v for v in samples if v['row']['area'] == a])
             for a in sorted({v['row']['area'] for v in samples})}
    return dict(scores=pin, audit=digest(Path(__file__).read_bytes()), samples=samples,
                total=describe(samples), areas=areas,
                full_ms=median(v['ms'][0] for v in samples),
                extra_ms=median(sum(v['ms'][1:]) for v in samples))


if __name__ == '__main__':
    root = Path(sys.argv[1])
    report = evaluate(root, sys.argv[2] if len(sys.argv) > 2 else SCORES)
    print('report', seal(root/run.HOME/'report.json', report))
    print('medians', report['full_ms'], report['extra_ms'])
    for name, record in {'total': report['total'], **report['areas']}.items():
        print(name, record['labels'], record['pairs'], record['methods'].get('same'))
    for key, value in report['total']['methods'].items():
        print(key, value)

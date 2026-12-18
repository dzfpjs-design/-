"""Join locked predictions with author labels. No event, timing or rate inference from stills."""
from collections import Counter
from io import BytesIO
import math
import os
from pathlib import Path
import sys

from PIL import Image

from scripts import fire_nemo_archive as nemo, fire_nemo_predict as validation
from scripts import fire_pyro25_archive as pyro, fire_pyro25_predict as sweep
from scripts import fire_public_split as split
from scripts.fire_onset import read, require, fingerprint, serialize
from scripts.fire_onset_rank import iou

PYRO_LABELS = '196c8364209f453f41c9c3e277a87f80c081e50f2089f1b8296c6431982a6a94'
LOCKS = ('b9dd7039e90b28576b7a25dad768188d9f9517ed811306280d0f29e82d8749d6',
         'b8d4ff3390afdfe311a823fd515aec55d87b623fc180d6e206c7583933ce4ce3')
DENSITY = {1: 'low', 3: 'mid', 5: 'high'}
MODES = ('source', 'wire')


def verify_pair(data, row):
    image = sweep._decode(data)
    require([image.shape[1], image.shape[0]] == row['size'] and
            fingerprint(image.tobytes()) == row['pixels'], 'Decoded image changed')
    with Image.open(BytesIO(data)) as im:
        rgb = im.convert('RGB')
        rgb.thumbnail((1280, 720))
        wire = BytesIO()
        rgb.save(wire, format='JPEG', quality=72, optimize=False)
    require(fingerprint(wire.getvalue()) == row['jpeg'], 'Transcoding differs')
    for mode in MODES:
        scores = row[mode]['scores']
        elapsed = row[mode]['elapsed']
        require(set(scores) == set(sweep.MODELS) and set(elapsed) == set(sweep.MODELS[:-1])
                and all(math.isfinite(v) and v >= 0 for v in elapsed.values()), 'Incomplete methods')
        for score, rect in scores.values():
            require(0 <= score <= 1 and ((rect is None and score < sweep.THRESHOLD)
                    or (rect and len(rect) == 4 and 0 <= rect[0] <= rect[2] <= 1
                        and 0 <= rect[1] <= rect[3] <= 1)), 'Invalid prediction')
        require(scores['supported'] == sweep.agree(scores['primary'], scores['windows'],
                [scores[k] for k in ('secondary', 'sensitive', 'raccoon')]), 'Incorrect fusion')


def load(folder, inputs, identity, lock):
    expected = fingerprint(serialize({**sweep.protocol(), 'images': identity}))
    read(folder/'protocol.json', expected)
    index = read(folder/'predictions.json', lock)
    blocks = index['blocks']
    require(index['plan'] == expected and set(blocks) == {f'{i:04d}.json'
            for i in range(0, len(inputs), 8)}, 'Incorrect prediction plan')
    rows = []
    for name in sorted(blocks):
        path = folder/'passes'/name
        batch = read(path, blocks[name])
        require(read(path.with_suffix('.receipt')) == blocks[name] and batch['plan'] == expected,
                'Receipt differs')
        start = len(rows)
        require([(r['file'], r['digest']) for r in batch['rows']] == inputs[start:start+8],
                'Wrong order or missing predictions')
        for row in batch['rows']:
            raw = sweep.original(folder, row['file'], row['digest'])
            verify_pair(raw, row)
            rows.append(row)
    require(len(rows) == len(inputs), 'Incomplete split')
    return rows


def yolo(text):
    boxes = []
    for line in text.splitlines():
        if not line.strip():
            continue
        kind, *coords = line.split()
        require(kind == '0' and len(coords) == 4, 'Unknown YOLO class or box')
        x, y, w, h = map(float, coords)
        corners = [x-w/2, y-h/2, x+w/2, y+h/2]
        require(0 < w <= 1 and 0 < h <= 1 and
                all(-1e-6 <= z <= 1+1e-6 for z in corners), 'Invalid YOLO box')
        region = [max(0., min(1., z)) for z in corners]
        require(region[2] > region[0] and region[3] > region[1], 'Empty YOLO region')
        boxes.append(dict(box=region, density='unknown'))
    return boxes


def pyro_labels(folder):
    entries = pyro.test_files(folder)
    labels = read(folder/'labels.json', PYRO_LABELS)['files']
    result = {}
    for entry in entries:
        key = entry['rfilename']
        if key not in labels:
            continue
        raw = pyro.checked(sweep.original(folder, key, labels[key]), entry)
        file = key.replace('/labels/', '/images/').removesuffix('.txt')+'.jpg'
        result[file] = yolo(raw.decode('utf8'))
    require(len(result) == 489 and sum(map(len, result.values())) == 487, 'Label inventory differs')
    return result


def coco(data, sizes):
    images = {v['id']: v for v in data['images']}
    require({v['id']: v['name'] for v in data['categories']} == DENSITY and
            len(images) == len(data['images']) == len(sizes), 'COCO inventory differs')
    result = {}
    for image in images.values():
        name = 'val_images/'+image['file_name']
        require(name not in result and sizes.get(name) == [image['width'], image['height']],
                'COCO image mismatch')
        result[name] = []
    ids = set()
    for v in data['annotations']:
        require(v['id'] not in ids and v['image_id'] in images and v['iscrowd'] == 0
                and v['category_id'] in DENSITY, 'Invalid COCO reference')
        ids.add(v['id'])
        item = images[v['image_id']]
        w, h = item['width'], item['height']
        x, y, dx, dy = v['bbox']
        require(0 <= x < x+dx <= w and 0 <= y < y+dy <= h, 'Invalid COCO box')
        result['val_images/'+item['file_name']].append(dict(
            box=[x/w, y/h, (x+dx)/w, (y+dy)/h], density=DENSITY[v['category_id']]))
    return result


def match(prediction, truth):
    score, box = prediction
    if score < sweep.THRESHOLD:
        return 'silent'
    if truth is None:
        return 'unscored'
    if not truth:
        return 'empty'
    overlaps = [iou(box, b['box']) for b in truth]
    # Only the top candidate is surfaced. One detection cannot recover several smoke plumes.
    return overlaps.index(max(overlaps)) if max(overlaps) >= .5 else 'off_target'


def small(size, label):
    l, t, r, b = label['box']
    return max((r-l)*size[0], (b-t)*size[1]) <= 48+1e-6


def hits(rows, mode, key):
    return {r['file'] for r in rows if isinstance(r['outcomes'][mode][key], int)}


def compare(rows, key):
    before, after = (hits(rows, mode, key) for mode in MODES)
    baseline = hits(rows, 'wire', 'primary')
    out = dict(lost=len(before-after), gained=len(after-before),
               extra=len(after-baseline), lost_to_primary=len(baseline-after))
    for mode in MODES:
        counts = Counter()
        times = []
        for row in rows:
            value = row['outcomes'][mode][key]
            if isinstance(value, int):
                label = row['labels'][value]
                counts['hit'] += 1
                counts[label['density']] += 1
                counts['small'] += int(small(row['size'], label))
            elif value != 'silent':
                counts[value] += 1
            if key != 'supported':
                times.append(row[mode]['elapsed'][key])
        if times:
            counts['p95_ms'] = sorted(times)[math.ceil(len(times)*.95)-1]
        out[mode] = dict(counts)
    return out


def summarize(rows):
    labels = [b for r in rows for b in r['labels'] or []]
    totals = dict(frames=len(rows), groups=len({r['group'] for r in rows}),
                  missing=sum(r['labels'] is None for r in rows),
                  empty=sum(r['labels'] == [] for r in rows),
                  positive=sum(bool(r['labels']) for r in rows), boxes=len(labels),
                  density=dict(Counter(b['density'] for b in labels)),
                  small=sum(small(r['size'], b) for r in rows for b in r['labels'] or []),
                  flags=dict(Counter(v for r in rows for v in r['flags'])))
    return dict(totals=totals, models={k: compare(rows, k) for k in sweep.MODELS})


def evaluate(folder, locks=LOCKS):
    sub = folder/'NEMO'
    items = sorted(read(folder/'images.json', sweep.IMAGES)['files'].items())
    first = load(folder, items, sweep.IMAGES, locks[0])
    second = load(sub, validation.inputs(sub), validation.IMAGES, locks[1])
    rows = first+second
    split.partition(folder, rows)
    annotations = pyro_labels(folder)
    more = coco(read(sub/'kaggle-v1-annotation_val.json', nemo.LABELS),
                {r['file']: r['size'] for r in second})
    require(annotations.keys() <= dict(items).keys() and all(more.values())
            and sum(map(len, more.values())) == 420, 'Unmatched label file or wrong totals')
    annotations.update(more)
    for row in rows:
        labels = annotations.get(row['file'])
        row['labels'] = labels
        row['outcomes'] = {mode: {k: match(pred, labels) for k, pred in row[mode]['scores'].items()}
                           for mode in MODES}
    subsets = {}
    for name, batch in [('pyro', first), ('nemo', second)]:
        subsets[name] = dict(all=summarize(batch),
                             screened=summarize([r for r in batch if not r['flags']]),
                             excluded=summarize([r for r in batch if r['flags']]))
    return dict(locks=locks, history=split.HISTORY_PIN, subsets=subsets, rows=rows)


if __name__ == '__main__':
    os.umask(0o077)
    require(len(sys.argv) in (2, 4), 'Expected archive [PYRO_LOCK NEMO_LOCK]')
    home = Path(sys.argv[1]).resolve()
    locks = tuple(sys.argv[2:]) or LOCKS
    result = evaluate(home, locks)
    print(pyro.seal(home/'paired-score.json', result))

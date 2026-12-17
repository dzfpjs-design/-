"""Offline one-to-one association on a frozen list of detections. No alert actions."""
import argparse
from collections import Counter, defaultdict
from pathlib import Path

from scripts import fire_track_score as source
from scripts.fire_onset import lock
from scripts.fire_plume_inputs import file_sha


def expanding(a, b):
    """A short-lived increase with a stable lower edge and most of the original footprint."""
    w, h = a[2] - a[0], a[3] - a[1]
    u, v = b[2] - b[0], b[3] - b[1]
    if not (0 < w*h < .15 and w*h < u*v < .15 and u <= 2*w and v <= 2*h):
        return False
    if abs(b[3]-a[3]) > .25*h or abs(b[2]+b[0]-a[2]-a[0]) > w:
        return False
    x = max(0., min(a[2], b[2])-max(a[0], b[0]))
    y = max(0., min(a[3], b[3])-max(a[1], b[1]))
    return x*y >= .8*w*h


def tracks(left, right, seconds, growth):
    """Associations use all proposals, including unlabelled competitors."""
    edges = set()
    if not 0 < seconds <= source.MAX_GAP:
        return edges
    for i, a in enumerate(left):
        for j, b in enumerate(right):
            if source.link(a, b, seconds) or (growth and seconds <= 90 and expanding(a, b)):
                edges.add((i, j))
    before = Counter(i for i, _ in edges)
    after = Counter(j for _, j in edges)
    # A split, a merge or a crossing is inconclusive. Never pick a plume by label.
    return {(i, j) for i, j in edges if before[i] == after[j] == 1}


def compare(pairs, boxes, hits):
    counts = defaultdict(Counter)
    for pair in pairs:
        dt = pair['dt']
        if dt > source.MAX_GAP:
            continue
        a, b = pair['a'], pair['b']
        x, y = a['digest'], b['digest']
        record = counts[pair['pool'], 'same' if pair['same_plume'] else 'different']
        record['pairs'] += 1
        i, j = hits[x].get(a['index']), hits[y].get(b['index'])
        if i is None or j is None:
            record['missing'] += 1
            continue
        record['visible'] += 1
        strict = (i, j) in tracks(boxes[x], boxes[y], dt, False)
        growing = (i, j) in tracks(boxes[x], boxes[y], dt, True)
        record.update(strict=int(strict), growing=int(growing),
                      gained=int(growing and not strict), lost=int(strict and not growing))
    return {pool+'/'+label: dict(count) for (pool, label), count in sorted(counts.items())}


def score(root):
    frames, detections, pairs = source.load(root)
    truth = {k: row['boxes'] for k, row in frames.items()}
    result = {'annotations': compare(pairs, truth, {k: {i: i for i in range(len(v))} for k, v in truth.items()})}
    for mode, line in [('top1', .5), ('dual', .5), ('tiled', .5), ('tiled', .2)]:
        rows = {k: source.select(d, mode, line) for k, d in detections.items()}
        boxes = {k: [x['box'] for x in row] for k, row in rows.items()}
        ids = {k: source.match(truth[k], row) for k, row in rows.items()}
        result[f'{mode}@{line}'] = compare(pairs, boxes, ids)
    return dict(pins=source.PINS, code={Path(f).name: file_sha(Path(f)) for f in
        (__file__, source.__file__, source.smoke_sequence.__file__, source.fire_onset_rank.__file__)},
        results=result)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    path = parser.parse_args().root
    lock(path/'跟踪核验/多目标/growth.json', score(path))

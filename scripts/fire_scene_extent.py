"""Compare two location estimates under exactly the same frozen review decisions."""
from pathlib import Path
import os
import sys

from scripts import fire_scene_replay as replay
from scripts import fire_scene_transfer as transfer
from scripts.fire_onset import read, require
from scripts.fire_onset_rank import iou

ARCHIVE = 'f7b18078206d8fdda82eed65be71f8603ae7f8f794c804233e637ddf25a99fb4'
TRANSFER = '92f713fd263c32775f662bb2f55e0e6ce4c1dadd5de494ea6052e28e04945205'


def extent(box, detections):
    """An inactive proposal cannot become active. Ignore a detector looking elsewhere."""
    if not box:
        return None
    l, t, r, b = box
    x, y = (l+r)/2, (t+b)/2
    nearby = [(p, region) for p, region in detections
              if region[0] <= x <= region[2] and region[1] <= y <= region[3]]
    return max(nearby, key=lambda item: item[0])[1] if nearby else box


def history(root, dest):
    output = read(dest/'sealed.json', ARCHIVE)['outputs']
    directory = root/'机位时序响应/detector'
    index = read(directory/'index.json', replay.rank.DETECTOR)
    results = {}
    for part in replay.rank.archive.REPLAY:
        data = read(directory/(part+'.json'), index['files'][part])
        for row in data['rows']:
            k = row['digest']
            current = output.pop(k)['active'][replay.PRIMARY]
            results[k] = dict(original=current, supported=extent(current, row['boxes']))
    require(not output, 'Missing exposures')
    return results


def separate(dest):
    stored = read(dest/'transfer.json', TRANSFER)
    raw = read(dest/'detector.json', stored['detector'])['boxes']
    require(raw.keys() == stored['results'].keys(), 'Independent replay changed')
    return {k: dict(original=row['joint'], supported=extent(row['joint'], raw[k]))
            for k, row in stored['results'].items()}


def predict(root, dest):
    return replay.seal(dest/'extent.json', dict(history=history(root, dest), extra=separate(dest)))


def evaluate(root, dest, pin):
    from scripts import fire_plume_metrics as report, fire_sprout_sizes as sizes
    data = read(dest/'extent.json', pin)
    for part in data.values():
        require(all(bool(v['original']) == bool(v['supported']) for v in part.values()),
                'Unexpected review decision')
    metrics = report.score(root, data['history'])
    original, supported = (metrics['combined'][k] for k in ('original', 'supported'))
    for attr in ('prior', 'per_day', 'daily_hints', 'marked_hints', 'unmarked_hints'):
        require(original[attr] == supported[attr], 'Review volume changed')
    plan = read(root/transfer.CASE/'plan.json', transfer.CASE_PIN)
    evidence = read(root/transfer.CASE/'c3-reading.json', plan['readings'])
    marked = {}
    for page in evidence:
        for mark in page['evidence']:
            predictions = data['extra'][mark['sha']]
            truth = [v/s for v, s in zip(mark['bbox'], [3072, 2048]*2, strict=True)]
            marked[mark['sha']] = dict(view=page['id'], index=mark['index'],
                iou={k: iou(b, truth) if b else None for k, b in predictions.items()})
    return replay.seal(dest/'extent-score.json', dict(input=pin, metrics=metrics, marked=marked,
                       size=sizes.score(root, data['history'])))


if __name__ == '__main__':
    os.umask(0o077)
    root, dest = (Path(x).resolve() for x in sys.argv[1:3])
    if len(sys.argv) == 3:
        print(predict(root, dest))
    else:
        print(evaluate(root, dest, sys.argv[3]))

"""Out-of-fit replay. The ONNX detector and the scene ranker use separate runtimes."""
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache
import os
from pathlib import Path
import sys

from scripts import fire_scene_archive as archive
from scripts.fire_onset import require, read, fingerprint, serialize
from scripts.fire_onset_rank import iou

CASE = '待核原片-1218'
DATES = '独立首烟'
CASE_PIN = '63bc7d8c69fb88843dd9ea37ae4a5cf9fa73b2b12171f4d6741918a4546b5e87'
DATES_PIN = 'd7138cde39918ec160b95273f9e19595c2e8ddd98cc4667408245f15c8feda53'


def photos(root):
    plan = read(root/CASE/'plan.json', CASE_PIN)
    frames = read(root/CASE/'c3-inputs.json', plan['inputs'])
    require(len(frames) == 90 and all(r['split'] == 'development' for r in frames),
            'Changed three-view archive')
    entries = [dict(file=CASE+'/'+r['file'], digest=r['sha256'], stamp=r['timestamp'],
                    group=r['file'].split('/')[0], size=[3072, 2048]) for r in frames]
    lock = read(root/DATES/'lock.json', DATES_PIN)
    additional = read(root/DATES/'inputs.json', lock['files']['inputs.json'])
    require(len(additional) == 286, 'Changed date archive')
    for row in additional:
        entries.append(dict(file=DATES+'/'+row['file'],
                            **{k: row[k] for k in ('digest', 'group', 'stamp', 'size')}))
    entries.sort(key=lambda r: (r['group'], r['stamp']))
    require(len(archive.clips.source.partition(entries)) == 14, 'Missing views')
    return entries


def independent(rows, prior):
    def sources(items):
        return ({r['digest'] for r in items}, {r['group'][:8] for r in items},
                {(r['group'].split('_')[-1], r['stamp']) for r in items})
    for a, b in zip(sources(rows), sources(prior), strict=True):
        require(not a.intersection(b), 'Cannot transfer across overlapping dates, exposures or bytes')


@lru_cache(maxsize=1)
def detector(root):
    from scripts import fire_canopy as engine
    return engine.load(root/engine.HOME/'权重', 'raccoon')


def detect(job):
    from scripts import fire_canopy as engine
    root, item = job
    return engine.detect(detector(root), engine.images.image(root, item))


def record(root, dest):
    from scripts import fire_canopy as engine
    rows = photos(root)
    with ProcessPoolExecutor(5) as pool:
        predictions = {r['digest']: v for r, v in zip(
            rows, pool.map(detect, [(root, row) for row in rows]), strict=True)}
    return archive.seal(dest/'detector.json', dict(inputs=fingerprint(serialize(rows)),
                        source=engine.MODELS['raccoon'][2], boxes=predictions))


def infer(root, dest, pin):
    from scripts import fire_scene_replay as replay
    rank = replay.rank
    xs = photos(root)
    prior = [r for part in (*archive.DEV, *archive.REPLAY) for r in archive.clips.dataset(root, part)[1]]
    independent(xs, prior)
    detections = read(dest/'detector.json', pin)
    require(detections['inputs'] == fingerprint(serialize(xs)) and
            detections['source'] == '613db7510865c48b3c1a9a4f6f2307a2822810490b121e5bb103ea8f1bf1f10b',
            'Incorrect transfer inputs')
    models = read(dest/'model.json', replay.MODEL)
    require(models['protocol'] == rank.protocol(), 'Unexpected fit')
    joint = models['models']['joint']
    model = read(dest/'joint.json', joint['pin'])
    cutoff = joint['calibration']['thresholds']['primary']['cutoff']
    archive.cv2.setNumThreads(1)
    scene = archive.memory.Scene()
    features, result = [], {}
    for item in xs:
        k = item['digest']
        found = scene.observe((item['group'], tuple(item['size'])), item['stamp'], k, archive.frame(root, item))
        boxes = detections['boxes'].pop(k)
        for i, p in enumerate(found['peaks']):
            attr = p['features']+[p['features'][0]/found['peaks'][0]['features'][0], float(i == 0)]
            p['joint'] = attr+rank.association(p['center'], boxes)
        features.append(found['peaks'])
        result[k] = dict(state=found['state'], frame=boxes[0][1] if boxes and boxes[0][0] >= .5 else None)
    require(not detections['boxes'], 'Extra detections')
    for item, pred in zip(xs, rank.predict(model, features), strict=True):
        result[item['digest']]['joint'] = pred['box'] if pred and pred['score'] > cutoff else None
    return archive.seal(dest/'transfer.json', dict(detector=pin, model=replay.MODEL, results=result))


def score(root, dest, pin):
    from scripts import fire_scene_replay as replay
    data = read(dest/'transfer.json', pin)
    require(data['model'] == replay.MODEL, 'Changed ranker')
    records = data['results']
    plan = read(root/CASE/'plan.json', CASE_PIN)
    items = read(root/CASE/'c3-inputs.json', plan['inputs'])
    evidence = read(root/CASE/'c3-reading.json', plan['readings'])
    lock = read(root/DATES/'lock.json', DATES_PIN)
    labels = read(root/DATES/'truth/labels.json', lock['files']['truth/labels.json'])
    times = {r['digest']: r['t'] for r in labels}
    result = {}
    for method in ('frame', 'joint'):
        groups = defaultdict(list)
        for row in photos(root):
            k = row['digest']
            if k in times and records[k][method]:
                groups[row['group']].append(times[k])
        views = {}
        for page in evidence:
            ordered = sorted([r for r in items if r['group'] == page['id']], key=lambda r: r['timestamp'])
            responses = [i for i, r in enumerate(ordered, 1) if records[r['sha256']][method]]
            located = []
            for mark in page['evidence']:
                row = ordered[mark['index']-1]
                require(row['sha256'] == mark['sha'] and row['timestamp'] == mark['stamp'],
                        'Different camera evidence')
                p = records[mark['sha']][method]
                truth = [v/s for v, s in zip(mark['bbox'], [3072, 2048]*2, strict=True)]
                if p and iou(p, truth) >= .5:
                    located.append(mark['index'])
            views[page['id']] = dict(responses=responses, located=located,
                                      distinct=page['distinct'], stamps=[r['timestamp'] for r in ordered])
        result[method] = dict(views=views, groups=groups,
            early=sum(any(0 <= t <= 60 for t in stamps) for stamps in groups.values()),
            before=sum(t < 0 for stamps in groups.values() for t in stamps))
    return archive.seal(dest/'transfer-score.json', dict(input=pin, results=result))


if __name__ == '__main__':
    os.umask(0o077)
    action, base, home, *args = sys.argv[1:]
    print({'record': record, 'infer': infer, 'score': score}[action](
        Path(base).resolve(), Path(home).resolve(), *args))

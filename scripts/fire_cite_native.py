"""Same-instant native vs archived smoke detections. No crop, retuning or operational alarms."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sys

from scripts import fire_cite_score as score, fire_cite_spatial as spatial
from scripts.fire_cite_archive import check
from scripts.fire_occurrence_source import digest, publish, verified_json

NATIVE = '56c32a8182fb51b86e768e28c6091abcec8230f85994e47cf52906ed911847d3'
ARMS = ('yolo11n', 'yolov8s')


def acquire(root, folder):
    from scripts.fire_corpus import BASE, request

    folder.mkdir(mode=0o700, exist_ok=True)
    check(not folder.is_symlink() and not folder.stat().st_mode & 0o077, 'Expected private original folder')
    entries, _, _ = score.validate_sources(root)
    targets = spatial.paired(root)

    def fetch(item):
        record = entries[item['key']]
        frame = record['frames'][item['index']]
        filename = item['image']['file']
        path = folder / filename
        check(not path.is_symlink() and not path.with_suffix('.jpg.part').is_symlink(), 'Unsafe image')
        url = BASE + record['name'] + '/' + frame['original']
        raw = request(url, path, jpeg=True)
        return filename, digest(raw)

    with ThreadPoolExecutor(3) as pool:
        hashes = dict(pool.map(fetch, targets.values()))
    check(len(hashes) == len(targets) and score.infer.digest(hashes) == NATIVE, 'Native archive changed')
    return hashes


def same_view(native, mirror):
    import cv2

    h, w = mirror.shape[:2]
    y, x = native.shape[:2]
    check(x > w and abs(y * w / x - h) <= 1, 'Different field of view')
    # An additional mismatch screen after exact URL, timestamp and byte checks.
    delta = cv2.absdiff(cv2.resize(native, (w, h), interpolation=cv2.INTER_AREA), mirror)
    error = float(delta.mean())
    check(error < 6, 'Inspect mismatched photos')
    return dict(width=x, height=y, average_absolute_change=round(error, 5))


def measure(root, folder, hashes):
    import cv2
    from scripts import fire_bench as bench

    cv2.setNumThreads(1)
    check(score.infer.digest(hashes) == NATIVE, 'Changed native hashes')
    settings = json.loads((Path.home()/'.config/generic-agents/smoke-runtime.json').read_bytes())
    model = bench.SmokeDetector(
        settings['GA_SMOKE_PRIMARY_ONNX'], settings['GA_SMOKE_SECONDARY_ONNX'],
        primary_sha256=bench.PRIMARY, secondary_sha256=bench.SECONDARY)
    index = verified_json(root/'replay/index.json', spatial.INDEX)
    plan = verified_json(root/'replay/plan.json', score.RUN)
    check(index['run'] == score.RUN and plan['recipe']['thresholds'][1] == bench.THRESHOLD == .5,
          'Changed reference settings')
    _, images, _ = score.validate_sources(root)
    results = {}
    packets = {}
    for item in spatial.paired(root).values():
        key = item['key']
        if key not in packets:
            packets[key] = score.packet(root/'replay', key, images[key], score.RUN, index['views'][key])
        row = packets[key][item['index']]
        name = item['image']['file']
        native = (folder/name).read_bytes()
        small = (root/'frames'/name).read_bytes()
        check(digest(native) == hashes[name] and digest(small) == row['sha256'] == item['image']['sha256'],
              'Images changed during comparison')
        full = bench._decode(native)
        low = bench._decode(small)
        view = same_view(full, low)
        reference = (row['yolo11n']['score'], row['temporal']['secondary'])
        for arm, predict, ref in zip(ARMS, (model.primary, model.secondary), reference, strict=True):
            old, original_box = predict(low)
            check(old == ref, 'Same detector did not reproduce reference score')
            new, box = predict(full)
            view[arm] = dict(mirror_score=old, native_score=new, mirror_box=original_box, native_box=box)
        results[name] = view
    check(results.keys() == hashes.keys(), 'Incomplete native comparison')
    report = dict(native=NATIVE, archive=spatial.INDEX, threshold=bench.THRESHOLD,
                  field_evidence=False, acceptance=False, records=results)
    target = folder/'pair.json'
    publish(target, report)
    print(digest(target.read_bytes()))


if __name__ == '__main__':
    os.umask(0o077)
    archive, originals = map(Path, sys.argv[1:])
    measure(archive, originals, acquire(archive, originals))

"""Independent reference detections. No access to archive annotations."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from scripts import fire_plume_replay as replay
from scripts.fire_onset import require, lock, read, fingerprint, serialize
from scripts.fire_plume_inputs import file_sha, partition


def setup(root, src):
    from generic_agents.fire_compute import load_detector
    import cv2
    cv2.setNumThreads(1)
    # Each process owns its detectors. No historical image enters the live queue.
    replay.PAIR = load_detector('cpu')
    require((replay.PAIR.primary.digest, replay.PAIR.secondary.digest)
            == (replay.bench.PRIMARY, replay.bench.SECONDARY), 'Detector mismatch')
    replay.THIRD = replay.bench.Candidate(root/'盲测/pyronear11.onnx')
    replay.VIT = replay.temporal.temporal_predictor(root/'盲测/temporal-model.bin', src)


def run(root, out, input_sha, workers):
    src = root/'独立首烟'
    require(file_sha(src/'inputs.json') == input_sha and 1 <= workers <= 5, 'Unverified input')
    rows = replay.intake(src)
    require(fingerprint((src/'inputs.json').read_bytes()) == input_sha, 'Inputs changed')
    groups = partition(rows)
    plan = dict(source=input_sha, detector=replay.bench._pin(),
                vit=[replay.temporal.TEMPORAL_CODE, replay.temporal.TEMPORAL_MODEL],
                code={f.name: file_sha(f) for f in (Path(__file__), Path(replay.__file__),
                      Path(replay.temporal.__file__))})
    out.mkdir(parents=True, mode=0o700, exist_ok=True)
    lock(out/'spec.json', plan)
    key = fingerprint(serialize(plan))
    todo, result = [], {}

    def accept(seq, predictions):
        ids = [r['digest'] for r in seq]
        require(ids == [i['key'] for i in predictions], 'Different order')
        lock(out/(ids[0]+'.json'), dict(rows=predictions, sha=replay.signature(key, ids, predictions)))
        result.update({v['key']: v for v in predictions})

    for group in groups:
        path = out/(group[0]['digest']+'.json')
        if path.exists():
            accept(group, read(path)['rows'])
        else:
            todo.append((src, group))
    if todo:
        with ProcessPoolExecutor(workers, initializer=setup, initargs=(root, src)) as pool:
            for (_, group), predictions in zip(todo, pool.map(replay.analyze, todo), strict=True):
                accept(group, predictions)
                print('reference', len(result), len(rows), flush=True)
    values = [result[r['digest']] for r in rows]
    lock(out/'frozen.json', dict(plan=key, sha=fingerprint(serialize(values)), rows=values))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('dest', type=Path)
    parser.add_argument('input_sha')
    parser.add_argument('--workers', type=int, default=4)
    args = parser.parse_args()
    run(args.root, args.dest/'reference', args.input_sha, args.workers)

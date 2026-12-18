"""Replay the gateway candidates on the complete historical prefix through the 60 s sample."""
from concurrent.futures import ProcessPoolExecutor
import os
from pathlib import Path
import sys

from scripts import fire_public_controls as controls, fire_pyro25_predict as sweep
from scripts.fire_auxiliary_score import join
from scripts.fire_onset import require, fingerprint, serialize
from scripts.fire_pyro25_archive import seal


def prefix(root):
    events, _ = join(root)
    batch = [r for r in events if r['t'] <= 60]
    require(len({v['key'] for v in batch}) == len(batch) == 1425, 'Changed historical prefix')
    return batch


def inputs(root):
    return [(v['file'], v['key'], v['group']) for v in prefix(root)]


def plan(items):
    return {**sweep.protocol(), 'images':fingerprint(serialize(items)),
            'implementation':fingerprint(Path(controls.__file__).read_bytes()),
            'prefix':fingerprint(Path(__file__).read_bytes())}


def run(root, workers):
    dest = root/'早期观测增补/首分钟'
    items = inputs(root)
    key = seal(dest/'control-plan.json', plan(items))
    jobs = [(root, dest/'results'/f'{i:04d}.json', key, items[i:i+8])
            for i in range(0, len(items), 8)]
    with ProcessPoolExecutor(workers, initializer=sweep.setup, initargs=(root,)) as pool:
        blocks = {}
        for j, pin in zip(jobs, pool.map(controls.job, jobs), strict=True):
            blocks[j[1].name] = pin
            if len(blocks)%10 == 0:
                print(len(blocks), len(jobs), flush=True)
    print(seal(dest/'controls.json', dict(plan=key, blocks=blocks)), flush=True)


if __name__ == '__main__':
    os.umask(0o077)
    run(Path(sys.argv[1]).resolve(), int(sys.argv[2]))
